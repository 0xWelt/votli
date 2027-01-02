"""Authenticated streams. Subscribe before reading, never infer closure from absence."""

import json
import time
from copy import deepcopy
from dataclasses import dataclass
from typing import TYPE_CHECKING

from votli.auth.terminal import require_terminal
from votli.core.errors import RejectedError
from votli.core.rest import invalid, row, rows, text, unique
from votli.core.streams import Ack, Gap, Message, Ready
from votli.core.values import epoch_ms, number, positive
from votli.exchanges.okx import client as api
from votli.exchanges.okx import queries
from votli.exchanges.okx.order import instrument
from votli.exchanges.okx.streams import Public
from votli.products.receipts import order_id


if TYPE_CHECKING:
    from collections.abc import AsyncGenerator

    import aiohttp

    from votli.core import models as m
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
    # The initial login also counts against the hourly control budget.
    control_limit = 479

    def control(self, key: str, topic: str, *, subscribe: bool) -> Row:
        channel, symbol = topic.split(':')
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
        if arg.get('instType') != 'SWAP':
            raise RejectedError('Unexpected product')
        topic = text(arg.get('channel')) + ':' + instrument(text(arg.get('instId')))
        if event is not None:
            return Ack(text(frame.get('id')), topic, frame.get('code', '0') == '0')
        return Message(topic, frame)


PRIVATE = Private()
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
    epoch_ms(order.get('uTime'))
    size = positive(order.get('sz'))
    filled = number(order.get('accFillSz'))
    state = order.get('state')
    if (
        state not in ('live', 'partially_filled', *TERMINAL)
        or filled > size
        or (state == 'filled' and size != filled)
        or (state == 'live' and filled)
        or (state == 'partially_filled' and not 0 < filled < size)
    ):
        raise ValueError('Invalid order progress')
    return order


class Orders:
    """Keep a bounded watermark per exchange order, never by reusable client ID."""

    def __init__(self, symbol: str):
        self.symbol = symbol
        self.latest: dict[str, Row] = {}

    def accept(self, raw: Row) -> Row | None:
        data = ordinary(raw, self.symbol)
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
        if len(self.latest) >= 2048:
            self.latest.pop(next(iter(self.latest)))
        self.latest[key] = deepcopy(data)
        return data


async def snapshot(auth: api.Auth, symbol: str, *, recovery: bool) -> tuple[list[Row], bool]:
    params = {'instType': 'SWAP', 'limit': '100'}
    pending = await queries.scoped(api.PENDING, symbol, auth, **params)
    history = await queries.scoped(api.ORDER_HISTORY, symbol, auth, **params) if recovery else []
    if any(r.get('state') in TERMINAL for r in pending) or any(
        r.get('state') not in TERMINAL for r in history
    ):
        raise ValueError('Unexpected snapshot state')
    return pending + history, max(len(pending), len(history)) >= 100


async def orders(pool: Pool, request: m.WatchOrders) -> AsyncGenerator[Row]:
    symbol = request.symbol
    auth = api.credentials()
    feed = pool.feed(PRIVATE, login=Login(auth))
    tracker = Orders(symbol)
    recovery = False
    async with feed.listen('orders:' + symbol, notify=True) as queue:
        while True:
            msg = await queue.get()
            if isinstance(msg, RejectedError):
                raise msg
            if isinstance(msg, Gap):
                recovery = True
                yield {'type': 'gap', 'reason': msg.reason, 'instId': symbol}
                continue
            if isinstance(msg, Ready):
                generation = queue.generation
                page, full = await snapshot(auth, symbol, recovery=recovery)
                if generation != queue.generation:
                    continue
                records = []
                for raw in page:
                    accepted = tracker.accept(raw)
                    if accepted is not None:
                        records.append(accepted)
                yield {
                    'type': 'snapshot',
                    'source': 'rest',
                    'instId': symbol,
                    'recovery': recovery,
                    'possiblyTruncated': full,
                    'data': records,
                }
                continue
            for raw in rows(msg.data.get('data')):
                if data := tracker.accept(raw):
                    yield {'type': 'order', 'instId': symbol, 'data': [data]}
