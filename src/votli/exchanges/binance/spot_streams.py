"""Signed Binance Spot WS API subscriptions. No order dispatch on this socket."""

import hmac
import json
import time
from copy import deepcopy
from dataclasses import dataclass
from typing import TYPE_CHECKING, Protocol

from votli.auth.terminal import require_terminal
from votli.core import models as m
from votli.core.errors import RejectedError
from votli.core.rest import invalid, one, row, rows, text, unique
from votli.core.streams import Ack, Gap, Message, Ready
from votli.core.values import epoch_ms, number, positive
from votli.exchanges.binance import client as api
from votli.exchanges.binance import spot_lists
from votli.products.market.prints import RecentIds
from votli.products.spot import models as s
from votli.products.spot import records


if TYPE_CHECKING:
    from collections.abc import AsyncGenerator, Callable

    import aiohttp

    from votli.core.streams import Login
    from votli.core.transport import Pool
    from votli.core.values import Row


ENDPOINT = 'wss://ws-api.binance.com:443/ws-api/v3'
TERMINAL = ('filled', 'rejected', 'canceled', 'expired', 'expired_in_match')


@dataclass(frozen=True, repr=False)
class Identity:
    auth: api.BinanceAuth

    async def __call__(self, _socket: aiohttp.ClientWebSocketResponse) -> None:
        # Authentication happens in the signed subscription, including on reconnect.
        try:
            require_terminal()
        except ValueError:
            raise RejectedError('Private session unavailable') from None


class Channel:
    endpoint = ENDPOINT
    control_limit = 3
    control_window = 1.0

    def __init__(self, auth: api.BinanceAuth, topic: str):
        self.auth = auth
        self.topic = topic
        self.event, _, self.symbol = topic.partition(':')
        self.subscription: int | None = None
        self.signature = ''

    def control(self, key: str, topic: str, *, subscribe: bool) -> Row:
        if topic != self.topic:
            raise RejectedError('Unexpected user data filter')
        if not subscribe:
            return {
                'method': 'userDataStream.unsubscribe',
                'id': key,
                'params': {'subscriptionId': self.subscription},
            }
        require_terminal()
        self.subscription = None
        stamp = time.time_ns() // 1_000_000
        selected = {'e': [self.event]}
        if self.symbol:
            selected['s'] = [self.symbol]
        encoded = json.dumps(selected, sort_keys=True, separators=(',', ':'), ensure_ascii=False)
        payload = f'apiKey={self.auth.key}&filter={encoded}&timestamp={stamp}'
        self.signature = hmac.digest(self.auth.secret.encode(), payload.encode(), 'sha256').hex()
        return {
            'method': 'userDataStream.subscribe.signature',
            'id': key,
            'params': {
                'apiKey': self.auth.key,
                'filter': selected,
                'timestamp': stamp,
                'signature': self.signature,
            },
        }

    def decode(self, raw: str) -> Ack | Message | None:
        frame = row(json.loads(raw, object_pairs_hook=unique, parse_constant=invalid))
        raw = json.dumps(frame)
        if any(
            s and (json.dumps(s) in raw or (len(s) >= 8 and s in raw))
            for s in (self.auth.key, self.auth.secret, self.signature)
        ):
            raise RejectedError('Unsafe user stream response')
        if frame.get('e') == 'serverShutdown' or (
            'subscriptionId' not in frame
            and isinstance(frame.get('event'), dict)
            and row(frame['event']).get('e') == 'serverShutdown'
        ):
            raise ValueError('User stream ended')
        if 'id' in frame:
            key = text(frame['id'])
            if key == 'ping' and frame.get('status') == 200:
                return None
            if frame.get('status') != 200:
                return Ack(key, self.topic, accepted=False)
            if self.subscription is not None:
                self.subscription = None
                return Ack(key, self.topic, subscribed=False)
            subscription = row(frame.get('result')).get('subscriptionId')
            if type(subscription) is not int or subscription < 0:
                raise RejectedError('Invalid subscription ID')
            self.subscription = subscription
            return Ack(key, self.topic, subscribed=True)
        if (
            type(frame.get('subscriptionId')) is not int
            or frame['subscriptionId'] != self.subscription
        ):
            raise RejectedError('Unexpected user stream ID')
        event = row(frame.get('event'))
        if event.get('e') in ('eventStreamTerminated', 'listenKeyExpired', 'serverShutdown'):
            raise ValueError('User stream ended')
        if event.get('e') != self.event or (self.symbol and event.get('s') != self.symbol):
            raise RejectedError('Unexpected user event')
        return Message(self.topic, event)

    async def ping(self, socket: aiohttp.ClientWebSocketResponse) -> None:
        await socket.send_json({'id': 'ping', 'method': 'ping'})


class UserData:
    endpoint = ENDPOINT

    def bind(self, login: Login, topic: str) -> Channel:
        if not isinstance(login, Identity):
            raise TypeError('Expected a Binance identity')
        return Channel(login.auth, topic)


USER = UserData()


class Tracker(Protocol):
    kind: str
    topic: str
    scope: Row

    def accept(self, data: Row) -> Row | None: ...
    def update(self, raw: Row) -> Row | None: ...
    async def snapshot(
        self, auth: api.BinanceAuth, recovery: bool, /
    ) -> tuple[list[Row], bool]: ...


def tracker_for(request: m.Watch, normalize: Callable[[Row, str], Row]) -> Tracker | None:
    if isinstance(request, m.WatchOrders):
        return Orders(request.symbol, normalize)
    if isinstance(request, m.WatchFills):
        return Fills(request.symbol)
    if isinstance(request, m.WatchAlgoOrders):
        return Lists(request.symbol)
    if isinstance(request, s.WatchBalance):
        return Balance(request.asset)
    return None


async def observe(pool: Pool, tracker: Tracker) -> AsyncGenerator[Row]:
    auth = api.credentials()
    feed = pool.scoped_feed(USER, Identity(auth), tracker.topic)
    recovery = False
    async with feed.listen(tracker.topic, notify=True) as queue:
        while True:
            msg = await queue.get()
            if isinstance(msg, RejectedError):
                raise msg
            if isinstance(msg, Gap):
                recovery = True
                yield {'type': 'gap', 'reason': msg.reason, **tracker.scope}
            elif isinstance(msg, Ready):
                generation = queue.generation
                items, full = await tracker.snapshot(auth, recovery)
                if generation == queue.generation:
                    yield {
                        'type': 'snapshot',
                        'source': 'rest',
                        **tracker.scope,
                        'recovery': recovery,
                        'possiblyTruncated': full,
                        'data': [r for raw in items if (r := tracker.update(raw)) is not None],
                    }
            elif data := tracker.accept(msg.data):
                yield {'type': tracker.kind, **tracker.scope, 'data': [data]}


class Orders:
    kind = 'order'

    def __init__(self, symbol: str, normalize: Callable[[Row, str], Row]):
        self.symbol = symbol
        self.topic = 'executionReport:' + symbol
        self.scope: Row = {'instId': symbol}
        self.normalize = normalize
        self.latest: dict[str, Row] = {}

    def update(self, raw: Row) -> Row | None:
        data = self.normalize(raw, self.symbol)
        key = text(data['ordId'])
        stamp = epoch_ms(data.get('updateTime'))
        size = positive(data.get('sz'))
        done = number(data.get('accFillSz'))
        state = data.get('state')
        if (
            state == 'unknown'
            or data.get('side') not in ('buy', 'sell')
            or (
                data.get('quantityUnit') == 'base'
                and (
                    done > size
                    or (state == 'filled' and done != size)
                    or (state == 'partially_filled' and done == size)
                )
            )
            or (state in ('live', 'pending') and done)
            or (state in ('filled', 'partially_filled') and not done)
        ):
            raise ValueError('Invalid spot order progress')
        prev = self.latest.get(key)
        if prev and (
            prev == data
            or prev['state'] in TERMINAL
            or stamp < epoch_ms(prev['updateTime'])
            or done < number(prev['accFillSz'])
        ):
            return None
        self.latest.pop(key, None)
        if len(self.latest) >= 4096:
            self.latest.pop(next(iter(self.latest)))
        self.latest[key] = data.copy()
        return data

    def accept(self, data: Row) -> Row | None:
        # During cancellation C identifies the original order, c the cancel request.
        native: Row = {
            'orderId': data.get('i'),
            'clientOrderId': data.get('C') or data.get('c'),
            'status': data.get('X'),
            'side': data.get('S'),
            'type': text(data.get('o')),
            'origQty': data.get('q'),
            'origQuoteOrderQty': data.get('Q'),
            'executedQty': data.get('z'),
            'price': data.get('p'),
            'stopPrice': data.get('P'),
            'timeInForce': data.get('f'),
            'icebergQty': data.get('F'),
            'cummulativeQuoteQty': data.get('Z'),
            'time': data.get('O'),
            'updateTime': data.get('T'),
            'orderListId': data.get('g'),
        }
        return self.update(native)

    async def snapshot(self, auth: api.BinanceAuth, recovery: bool) -> tuple[list[Row], bool]:
        pending = api.rows(await api.get(api.SPOT_OPEN, auth, symbol=self.symbol), self.symbol)
        if any(
            x.get('status') not in ('NEW', 'PENDING_NEW', 'PARTIALLY_FILLED', 'PENDING_CANCEL')
            for x in pending
        ):
            raise ValueError('Unexpected open order state')
        history = (
            api.rows(
                await api.get(api.SPOT_HISTORY, auth, symbol=self.symbol, limit=1000), self.symbol
            )
            if recovery
            else []
        )
        return pending + history, len(history) >= 1000


def trade_id(value: object) -> int:
    if type(value) is not int or value < 0:
        raise ValueError('Invalid Binance spot trade ID')
    return value


class Fills:
    kind = 'fill'
    page_size = 1000

    def __init__(self, symbol: str):
        self.symbol = symbol
        self.topic = 'executionReport:' + symbol
        self.scope: Row = {'instId': symbol}
        self.seen = RecentIds()
        self.last: int | None = None

    def update(self, raw: Row) -> Row | None:
        identifier = trade_id(raw.get('id'))
        item = records.my_trade(raw, self.symbol)
        item['fillTime'] = epoch_ms(raw.get('time'))
        if self.seen.duplicate(item):
            return None
        self.last = max(identifier, self.last or 0)
        return item

    def accept(self, data: Row) -> Row | None:
        if data.get('x') != 'TRADE':
            return None
        if data.get('S') not in ('BUY', 'SELL') or positive(data.get('l')) > number(data.get('z')):
            raise ValueError('Invalid execution report')
        return self.update(
            {
                'orderId': data.get('i'),
                'id': data.get('t'),
                'price': data.get('L'),
                'qty': data.get('l'),
                'quoteQty': data.get('Y'),
                'isBuyer': data['S'] == 'BUY',
                'time': data.get('T'),
                'commission': data.get('n'),
                'commissionAsset': data.get('N'),
            }
        )

    async def snapshot(self, auth: api.BinanceAuth, recovery: bool) -> tuple[list[Row], bool]:
        # The cursor is inclusive. Replay the last known ID so REST and WS can overlap.
        start = self.last if recovery else None
        result: list[Row] = []
        for _ in range(20):
            cursor = {} if start is None else {'from_id': start}
            page = api.rows(
                await api.get(
                    api.SPOT_FILLS, auth, symbol=self.symbol, limit=self.page_size, **cursor
                ),
                self.symbol,
            )
            ids = [trade_id(item.get('id')) for item in page]
            if (
                len(ids) > self.page_size
                or ids != sorted(set(ids))
                or (ids and start is not None and ids[0] < start)
            ):
                raise ValueError('Invalid myTrades cursor')
            result.extend(page)
            if len(page) < self.page_size:
                return result, False
            if start is None:
                break
            start = ids[-1] + 1
        return result, True


class Lists:
    kind = 'algo_order'

    def __init__(self, symbol: str):
        self.symbol = symbol
        self.topic = 'listStatus:' + symbol
        self.scope: Row = {'instId': symbol}
        self.latest: dict[str, Row] = {}

    def update(self, raw: Row) -> Row | None:
        key = text(raw['algoId'])
        previous = self.latest.get(key)
        if previous and (
            previous == raw
            or previous['state'] != 'live'
            or epoch_ms(raw['transactionTime']) < epoch_ms(previous['transactionTime'])
        ):
            return None
        self.latest.pop(key, None)
        if len(self.latest) >= 4096:
            self.latest.pop(next(iter(self.latest)))
        self.latest[key] = deepcopy(raw)
        return raw

    def accept(self, data: Row) -> Row | None:
        if data.get('s') != self.symbol:
            raise ValueError('Unexpected list symbol')
        item = spot_lists.record(
            {
                'symbol': data.get('s'),
                'orderListId': data.get('g'),
                'contingencyType': data.get('c'),
                'listStatusType': data.get('l'),
                'listOrderStatus': data.get('L'),
                'listClientOrderId': data.get('C'),
                'transactionTime': data.get('T'),
                'orders': [
                    {'symbol': r.get('s'), 'orderId': r.get('i'), 'clientOrderId': r.get('c')}
                    for r in rows(data.get('O'))
                ],
            }
        )
        return self.update(item)

    async def snapshot(self, auth: api.BinanceAuth, recovery: bool) -> tuple[list[Row], bool]:
        active = spot_lists.for_symbol(
            api.rows(await api.get(api.SPOT_OPEN_LISTS, auth)), self.symbol
        )
        if any(item['state'] != 'live' for item in active):
            raise ValueError('Unexpected inactive order list')
        if not recovery:
            return active, False
        page = api.rows(await api.get(api.SPOT_LIST_HISTORY, auth, limit=1000))
        if len(page) > 1000:
            raise ValueError('Oversized list snapshot')
        return active + spot_lists.for_symbol(page, self.symbol), len(page) == 1000


class Balance:
    kind = 'balance'
    topic = 'outboundAccountPosition'

    def __init__(self, asset: str):
        self.asset = asset
        self.scope: Row = {'ccy': asset}
        self.latest: Row | None = None

    def update(self, raw: Row) -> Row | None:
        free, locked = text(raw.get('free')), text(raw.get('locked'))
        number(free)
        number(locked)
        stamp = epoch_ms(raw.get('updateTime'))
        data: Row = {'asset': self.asset, 'free': free, 'locked': locked, 'updateTime': stamp}
        if self.latest and (self.latest == data or epoch_ms(self.latest['updateTime']) > stamp):
            return None
        self.latest = data.copy()
        return data

    def accept(self, data: Row) -> Row | None:
        # The venue's asset-level filter doesn't apply to this event type.
        matches = [r for r in rows(data.get('B')) if r.get('a') == self.asset]
        if not matches:
            return None
        item = one(matches)
        return self.update(
            {'free': item.get('f'), 'locked': item.get('l'), 'updateTime': data.get('u')}
        )

    async def snapshot(self, auth: api.BinanceAuth, _recovery: bool) -> tuple[list[Row], bool]:
        account = api.row(await api.get(api.SPOT_ACCOUNT, auth, omit_zero_balances='false'))
        if account.get('accountType') != 'SPOT':
            raise ValueError('Unexpected Binance account type')
        matches = [r for r in rows(account.get('balances')) if r.get('asset') == self.asset]
        if not matches:
            return [], False
        return [one(matches) | {'updateTime': account.get('updateTime')}], False
