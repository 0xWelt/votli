"""Authenticated streams. Subscribe before reading, never infer closure from absence."""

import json
import time
from copy import deepcopy
from dataclasses import dataclass
from itertools import pairwise
from typing import TYPE_CHECKING, Protocol

from votli.auth.terminal import require_terminal
from votli.core import models as m
from votli.core.errors import RejectedError
from votli.core.rest import invalid, row, rows, text, unique
from votli.core.streams import Ack, Gap, Message, Ready
from votli.core.values import epoch_ms, number, positive
from votli.exchanges.okx import algos, order_history, queries
from votli.exchanges.okx import client as api
from votli.exchanges.okx.order import instrument
from votli.exchanges.okx.private_account import Balance, Positions
from votli.exchanges.okx.streams import Public
from votli.products.market.prints import RecentIds
from votli.products.receipts import order_id


if TYPE_CHECKING:
    from collections.abc import AsyncGenerator

    import aiohttp

    from votli.core.streams import Queue
    from votli.core.transport import Pool
    from votli.core.values import Row


def decode(raw: str) -> Row:
    return row(json.loads(raw, object_pairs_hook=unique, parse_constant=invalid))


@dataclass(frozen=True, repr=False)
class Login:
    auth: api.Auth

    async def __call__(self, socket: aiohttp.ClientWebSocketResponse) -> None:
        try:
            require_terminal()
            timestamp = str(int(time.time()))
            signature = self.auth.sign((timestamp + 'GET/users/self/verify').encode())
            payload = {
                'apiKey': self.auth.key,
                'passphrase': self.auth.passphrase,
                'timestamp': timestamp,
                'sign': signature,
            }
            await socket.send_json({'op': 'login', 'args': [payload]})
            reply = decode(await socket.receive_str(timeout=10))
            if reply.get('event') != 'login' or reply.get('code') != '0':
                raise RejectedError('Private login failed')
        except ValueError, TypeError, TimeoutError:
            raise RejectedError('Private login unavailable') from None


class Private(Public):
    endpoint = 'wss://ws.okx.com/ws/v5/private'
    spot = False
    # The initial login also counts against the hourly control budget.
    control_limit = 479

    def control(self, key: str, topic: str, *, subscribe: bool) -> Row:
        channel, symbol = topic.split(':')
        if channel == 'account' and (self.spot or symbol == 'USDT'):
            arg = {'channel': channel, 'ccy': symbol}
        elif self.spot:
            arg = {'channel': channel, 'instType': 'SPOT', 'instId': symbol}
        else:
            arg = {'channel': channel, 'instType': 'SWAP', 'instId': instrument(symbol)}
        return {'id': key, 'op': 'subscribe' if subscribe else 'unsubscribe', 'args': [arg]}

    def decode(self, raw: str) -> Ack | Message | None:
        if raw == 'pong':
            return None
        frame = decode(raw)
        event = frame.get('event')
        if event == 'channel-conn-count':
            return None
        if event == 'error' and frame.get('id'):
            return Ack(text(frame['id']), accepted=False)
        if event not in (None, 'subscribe', 'unsubscribe'):
            raise RejectedError('Private subscription lost')
        arg = row(frame.get('arg'))
        if self.spot and event is None and arg.get('channel') == 'account' and 'ccy' not in arg:
            # A currency-scoped push can carry the asset solely in details.
            assets = {
                text(d.get('ccy'))
                for item in rows(frame.get('data'))
                for d in rows(item.get('details'))
            }
            if not assets:
                return None
            if len(assets) != 1:
                raise RejectedError('Ambiguous currency update')
            arg = arg | {'ccy': assets.pop()}
        topic = private_topic(arg, push=event is None, spot=self.spot)
        if event is not None:
            return Ack(
                text(frame.get('id')),
                topic,
                frame.get('code', '0') == '0',
                subscribed=event == 'subscribe',
            )
        return Message(topic, frame)


def private_topic(arg: Row, *, push: bool, spot: bool) -> str:
    if spot:
        if arg.get('channel') == 'account':
            return 'account:' + text(arg.get('ccy'))
        if arg.get('instType') != 'SPOT':
            raise RejectedError('Unexpected product')
        return text(arg.get('channel')) + ':' + text(arg.get('instId'))
    if arg.get('channel') == 'account':
        # Account pushes can omit ccy in the envelope. Validate the details as well.
        if arg.get('ccy') == 'USDT' or (push and 'ccy' not in arg):
            return 'account:USDT'
        raise RejectedError('Unexpected currency')
    if arg.get('instType') != 'SWAP':
        raise RejectedError('Unexpected product')
    return text(arg.get('channel')) + ':' + instrument(text(arg.get('instId')))


class Business(Private):
    endpoint = 'wss://ws.okx.com/ws/v5/business'


class Cash(Private):
    spot = True


class CashBusiness(Business):
    spot = True


PRIVATE = Private()
CASH = Cash()
CASH_BUSINESS = CashBusiness()
BUSINESS = Business()
TERMINAL = ('filled', 'canceled', 'mmp_canceled')


def ordinary(raw: Row, symbol: str) -> Row:
    if (
        not queries.matches(raw, symbol)
        or raw.get('instType') != 'SWAP'
        or raw.get('settleCcy', 'USDT') != 'USDT'
    ):
        raise ValueError('Unexpected order scope')
    order = queries.summary(raw, 'detail') | queries.pick(
        raw, 'tradeId fillSz fillPx fillTime cTime'
    )
    order_id(text(order.get('ordId')))
    check_progress(order)
    return order


def check_progress(order: Row) -> None:
    epoch_ms(order.get('uTime'))
    size = positive(order.get('sz'))
    filled = number(order.get('accFillSz'))
    state = order.get('state')
    # Cash market orders may specify quote size but always report fills in base.
    same_unit = order.get('quantityUnit') != 'quote'
    if (
        state not in ('live', 'partially_filled', *TERMINAL)
        or (same_unit and filled > size)
        or (state == 'filled' and (not filled or (same_unit and size != filled)))
        or (state == 'live' and filled)
        or (state == 'partially_filled' and (not filled or (same_unit and filled >= size)))
    ):
        raise ValueError('Invalid order progress')


class Tracker(Protocol):
    symbol: str
    channel: str
    kind: str

    async def page(self, auth: api.Auth, recovery: bool, /) -> tuple[list[Row], bool]: ...
    def baseline(self, raw: Row) -> Row | None: ...
    def accept(self, raw: Row) -> Row | None: ...


# Bound each native list independently so a busy family never hides another one.
MAX_PAGES = 20
MAX_ROWS = MAX_PAGES * order_history.PAGE


async def snapshot_pages(
    path: str,
    symbol: str,
    auth: api.Auth,
    *,
    paginate: bool = True,
    spot: bool = False,
    **params: str,
) -> tuple[list[Row], bool]:
    cursor = {
        api.PENDING: 'ordId',
        api.ORDER_HISTORY: 'ordId',
        api.ALGOS: 'algoId',
        api.ALGO_HISTORY: 'algoId',
        api.FILLS: 'billId',
    }[path]
    result: list[Row] = []
    for _ in range(MAX_PAGES):
        if spot:
            page = await api.get(
                path, auth, instId=symbol, instType='SPOT', limit=str(order_history.PAGE), **params
            )
            if any(r.get('instType') != 'SPOT' or r.get('instId') != symbol for r in page):
                raise ValueError('Unexpected OKX cash snapshot')
        else:
            page = await queries.scoped(
                path, symbol, auth, instType='SWAP', limit=str(order_history.PAGE), **params
            )
        if len(page) > order_history.PAGE:
            raise ValueError('Oversized OKX snapshot')
        if not page:
            return result, False
        full = len(page) == order_history.PAGE
        if 'after' in params or (paginate and full):
            try:
                identifiers = [int(order_id(text(r.get(cursor)))) for r in page]
            except ValueError:
                # Keep a first page without a usable cursor, never append an unverified continuation.
                return result or page, True
            if ('after' in params and max(identifiers) >= int(params['after'])) or any(
                older >= newer for newer, older in pairwise(identifiers)
            ):
                return result or page, True
            params['after'] = str(identifiers[-1])
        result.extend(page)
        if not full:
            return result, False
        if not paginate:
            break
    return result, True


class Orders:
    """Keep a bounded watermark per exchange order, never by reusable client ID."""

    kind = 'order'
    channel = 'orders'
    spot = False
    parse = staticmethod(ordinary)

    def __init__(self, symbol: str):
        self.symbol = symbol
        self.latest: dict[str, Row] = {}

    def accept(self, raw: Row) -> Row | None:
        data = self.parse(raw, self.symbol)
        key = text(data['ordId'])
        previous = self.latest.get(key)
        if previous and (
            previous == data
            or previous['state'] in TERMINAL
            or epoch_ms(data['uTime']) < epoch_ms(previous['uTime'])
            or number(data['accFillSz']) < number(previous['accFillSz'])
        ):
            return None
        self.latest.pop(key, None)
        if len(self.latest) >= 2 * MAX_ROWS:
            self.latest.pop(next(iter(self.latest)))
        self.latest[key] = deepcopy(data)
        return data

    baseline = accept

    async def page(self, auth: api.Auth, recovery: bool) -> tuple[list[Row], bool]:
        pending, full = await snapshot_pages(api.PENDING, self.symbol, auth, spot=self.spot)
        history: list[Row] = []
        if recovery:
            history, truncated = await snapshot_pages(
                api.ORDER_HISTORY, self.symbol, auth, spot=self.spot
            )
            full |= truncated
        if any(r.get('state') in TERMINAL for r in pending) or any(
            r.get('state') not in TERMINAL for r in history
        ):
            raise ValueError('Unexpected snapshot state')
        return pending + history, full


class AlgoOrders:
    kind = 'algo_order'
    channel = 'orders-algo'
    groups: tuple[str, ...] = ('conditional,oco', 'trigger')
    spot = False

    def __init__(self, symbol: str):
        self.symbol = symbol
        self.latest: dict[str, Row] = {}

    async def page(self, auth: api.Auth, recovery: bool) -> tuple[list[Row], bool]:
        combined: list[Row] = []
        full = False
        for group in self.groups:
            pending, truncated = await snapshot_pages(
                api.ALGOS, self.symbol, auth, spot=self.spot, ordType=group
            )
            combined.extend(checked_page(pending, group, ('live', 'pause', 'partially_effective')))
            full |= truncated
            if recovery:
                for state in order_history.STATES:
                    history, truncated = await snapshot_pages(
                        api.ALGO_HISTORY,
                        self.symbol,
                        auth,
                        spot=self.spot,
                        state=state,
                        ordType=group,
                    )
                    allowed = (state, 'partially_failed') if state == 'order_failed' else (state,)
                    combined.extend(checked_page(history, group, allowed))
                    full |= truncated
        return combined, full

    def parse(self, raw: Row) -> Row | None:
        if (
            not queries.matches(raw, self.symbol)
            or raw.get('instType') != 'SWAP'
            or raw.get('ordType') not in ('oco', 'conditional', 'trigger')
        ):
            raise ValueError('Unexpected strategy update')
        return order_history.strategy(raw, self.symbol)

    def accept(self, raw: Row) -> Row | None:
        data = self.parse(raw)
        if data is None:
            return None
        if data.get('state') not in algos.ENUMS['state']:
            raise ValueError('Unexpected strategy state')
        key = text(data['algoId'])
        updated = epoch_ms(data.get('uTime'))
        previous = self.latest.get(key)
        if previous and (
            previous == data
            or previous['state'] in order_history.STATES
            or updated < epoch_ms(previous['uTime'])
        ):
            return None
        self.latest.pop(key, None)
        if len(self.latest) >= len(self.groups) * (1 + len(order_history.STATES)) * MAX_ROWS:
            self.latest.pop(next(iter(self.latest)))
        self.latest[key] = deepcopy(data)
        return data

    baseline = accept


def checked_page(page: list[Row], group: str, states: tuple[str, ...]) -> list[Row]:
    if any(r.get('ordType') not in group.split(',') or r.get('state') not in states for r in page):
        raise ValueError('Unexpected strategy snapshot')
    return page


class IncompleteFillError(Exception):
    """An execution is reported without enough evidence for a per-trade result."""


async def fill_page(
    auth: api.Auth,
    symbol: str,
    oid: str | None = None,
    *,
    recovery: bool = True,
    spot: bool = False,
) -> tuple[list[Row], bool]:
    params: dict[str, str] = {}
    if oid is not None:
        params['ordId'] = oid
    page, truncated = await snapshot_pages(
        api.FILLS, symbol, auth, paginate=recovery, spot=spot, **params
    )
    if oid is not None and any(r.get('ordId') != oid for r in page):
        raise ValueError('Unexpected fill order')
    return sorted(page, key=lambda r: epoch_ms(r.get('fillTime'))), truncated


class Fills:
    kind = 'fill'
    channel = 'orders'
    spot = False
    parse_order = staticmethod(ordinary)

    def __init__(self, symbol: str):
        self.symbol = symbol
        self.seen = RecentIds()
        self.totals: dict[str, str] = {}
        self.missing: dict[str, str] = {}

    async def page(self, auth: api.Auth, recovery: bool) -> tuple[list[Row], bool]:
        return await fill_page(auth, self.symbol, recovery=recovery, spot=self.spot)

    def accept(self, raw: Row) -> Row | None:
        order = self.parse_order(raw, self.symbol)
        key = text(order['ordId'])
        total = text(order['accFillSz'])
        previous = self.totals.get(key, '0')
        size = number(raw.get('fillSz') or '0')
        if size > number(total):
            raise ValueError('Fill exceeds cumulative quantity')
        detailed = raw.get('tradeId') and size
        if (
            number(total) > number(previous) + (size if detailed else 0)
            and self.missing.get(key) != total
        ):
            if len(self.missing) >= 2048:
                self.missing.pop(next(iter(self.missing)))
            self.missing[key] = total
            raise IncompleteFillError
        return self.from_order(raw)

    def from_order(self, raw: Row) -> Row | None:
        # fee on an order is cumulative. Only fillFee belongs to this trade.
        if not raw.get('tradeId') or not number(raw.get('fillSz') or '0'):
            return None
        return self.baseline(raw | {'fee': raw.get('fillFee'), 'feeCcy': raw.get('fillFeeCcy')})

    def baseline(self, raw: Row) -> Row | None:
        data = self.parse(raw)
        if data is not None:
            key = text(data['ordId'])
            if key not in self.totals and len(self.totals) >= 2048:
                self.totals.pop(next(iter(self.totals)))
            self.totals[key] = format(
                number(self.totals.get(key, '0')) + positive(data['sz' if self.spot else 'fillSz']),
                'f',
            )
        return data

    def parse(self, raw: Row) -> Row | None:
        if (
            not queries.matches(raw, self.symbol)
            or raw.get('instType') != 'SWAP'
            or raw.get('settleCcy', 'USDT') != 'USDT'
        ):
            raise ValueError('Unexpected fill scope')
        data = queries.summary(raw, 'fills') | queries.pick(raw, 'fillTime')
        order_id(text(data.get('ordId')))
        order_id(text(data.get('tradeId')))
        epoch_ms(data.get('fillTime'))
        positive(data.get('fillPx'))
        positive(data.get('fillSz'))
        return None if self.seen.duplicate(data) else data


def scope(tracker: Tracker) -> Row:
    return {'ccy' if isinstance(tracker, Balance) else 'instId': tracker.symbol}


async def baseline_event(
    tracker: Tracker,
    auth: api.Auth,
    queue: Queue,
    *,
    recovery: bool,
    oid: str | None = None,
) -> Row | None:
    generation = queue.generation
    if oid is not None:
        if not isinstance(tracker, Fills):
            raise ValueError('Only fills can recover by order ID')
        page, full = await fill_page(auth, tracker.symbol, oid, spot=tracker.spot)
    else:
        page, full = await tracker.page(auth, recovery)
    if generation != queue.generation:
        return None
    return {
        'type': 'snapshot',
        'source': 'rest',
        **scope(tracker),
        'recovery': recovery,
        'possiblyTruncated': full,
        'data': [r for raw in page if (r := tracker.baseline(raw)) is not None],
    }


def tracker_for(request: m.Watch) -> Tracker | None:
    if isinstance(request, m.WatchOrders):
        return Orders(request.symbol)
    if isinstance(request, m.WatchFills):
        return Fills(request.symbol)
    if isinstance(request, m.WatchAlgoOrders):
        return AlgoOrders(request.symbol)
    if isinstance(request, m.WatchPositions):
        return Positions(request.symbol)
    if isinstance(request, m.WatchBalance):
        return Balance()
    return None


async def observe(
    pool: Pool, tracker: Tracker, *, adapter: Private | None = None
) -> AsyncGenerator[Row]:
    symbol = tracker.symbol
    auth = api.credentials()
    adapter = adapter or (BUSINESS if tracker.channel == 'orders-algo' else PRIVATE)
    feed = pool.feed(adapter, login=Login(auth))
    recovery = False
    async with feed.listen(tracker.channel + ':' + symbol, notify=True) as queue:
        while True:
            msg = await queue.get()
            if isinstance(msg, RejectedError):
                raise msg
            if isinstance(msg, Gap):
                recovery = True
                yield {'type': 'gap', 'reason': msg.reason, **scope(tracker)}
                continue
            if isinstance(msg, Ready):
                if event := await baseline_event(tracker, auth, queue, recovery=recovery):
                    yield event
                continue
            generation = queue.generation
            for raw in rows(msg.data.get('data')):
                if generation != queue.generation:
                    break
                try:
                    if data := tracker.accept(raw):
                        yield {'type': tracker.kind, **scope(tracker), 'data': [data]}
                except IncompleteFillError:
                    oid = order_id(text(raw.get('ordId')))
                    yield {
                        'type': 'gap',
                        'reason': 'incomplete_fill',
                        'instId': symbol,
                        'ordId': oid,
                    }
                    if generation != queue.generation:
                        break
                    if event := await baseline_event(tracker, auth, queue, recovery=True, oid=oid):
                        yield event
                    if (
                        generation == queue.generation
                        and isinstance(tracker, Fills)
                        and (data := tracker.from_order(raw))
                    ):
                        yield {'type': tracker.kind, 'instId': symbol, 'data': [data]}
