"""Kalshi Predictions market streams require a signed WebSocket handshake."""

import json
from dataclasses import dataclass
from typing import TYPE_CHECKING

from votli.auth.terminal import require_terminal
from votli.core import models as m
from votli.core.errors import RejectedError
from votli.core.rest import fields, invalid, row, rows, text, unique
from votli.core.streams import Ack, Gap, Message
from votli.core.values import epoch_ms, number
from votli.exchanges.kalshi import book, client, market
from votli.exchanges.kalshi.auth import Session
from votli.products.market.prints import RecentIds


if TYPE_CHECKING:
    from collections.abc import AsyncGenerator

    import aiohttp

    from votli.core.streams import Feed, Login
    from votli.core.transport import Pool
    from votli.core.values import Row


PATH = '/trade-api/ws/v2'
ENDPOINT = 'wss://external-api-ws.kalshi.com' + PATH


def terminal() -> None:
    try:
        require_terminal()
    except ValueError:
        raise RejectedError('Kalshi requires an interactive terminal') from None


@dataclass(frozen=True, repr=False, eq=False)
class Identity:
    __hash__ = None
    auth: Session

    def __eq__(self, other: object) -> bool:
        return (
            isinstance(other, Identity)
            and self.auth.key_id == other.auth.key_id
            and self.auth.key.public_key() == other.auth.key.public_key()
        )

    async def __call__(self, _socket: aiohttp.ClientWebSocketResponse) -> None:
        terminal()


def identifier(value: object) -> int:
    if type(value) is not int or value < 1:
        raise RejectedError('Invalid Kalshi identifier')
    return value


class Channel:
    endpoint = ENDPOINT
    control_limit = 2
    control_window = 1.0

    def __init__(self, auth: Session, topic: str):
        self.auth = auth
        self.topic = topic
        self.name, _, markets = topic.partition(':')
        self.symbols = markets.split(',')
        self.sid: int | None = None
        self.probe = 1_000_000_000

    @property
    def headers(self) -> dict[str, str]:
        # Feed requests fresh headers immediately before each handshake.
        terminal()
        return self.auth.sign('GET', PATH, '', b'')

    def control(self, key: str, topic: str, *, subscribe: bool) -> Row:
        if self.topic != topic:
            raise RejectedError('Unexpected Kalshi subscription scope')
        if not subscribe:
            return {
                'id': int(key),
                'cmd': 'unsubscribe',
                'params': {'sids': [identifier(self.sid)]},
            }
        self.sid = None
        params: Row = {'channels': [self.name], 'market_tickers': self.symbols}
        if self.name == book.CHANNEL:
            params['use_yes_price'] = True
        return {'id': int(key), 'cmd': 'subscribe', 'params': params}

    async def ping(self, socket: aiohttp.ClientWebSocketResponse) -> None:
        # aiohttp replies to control PING frames. Check an idle subscription by ID.
        self.probe += 1
        await socket.send_json({'id': self.probe, 'cmd': 'list_subscriptions'})

    def decode(self, raw: str) -> Ack | Message | None:
        frame = row(json.loads(raw, object_pairs_hook=unique, parse_constant=invalid))
        kind = frame.get('type')
        if kind == 'error':
            raise RejectedError('Kalshi subscription rejected')
        if kind == 'subscribed':
            payload = row(frame.get('msg'))
            if payload.get('channel') != self.name or self.sid is not None:
                raise RejectedError('Wrong Kalshi channel')
            self.sid = identifier(payload.get('sid'))
            return Ack(str(identifier(frame.get('id'))), self.topic, subscribed=True)
        if kind == 'ok' and frame.get('id') == self.probe:
            if not any(
                v.get('channel') == self.name and identifier(v.get('sid')) == self.sid
                for v in rows(frame.get('msg'))
            ):
                raise RejectedError('Missing Kalshi subscription')
            return None
        if identifier(frame.get('sid')) != self.sid:
            raise RejectedError('Wrong Kalshi subscription ID')
        if kind == 'unsubscribed':
            self.sid = None
            key = str(identifier(frame['id'])) if 'id' in frame else None
            return Ack(key, self.topic, subscribed=False)
        return self.update(frame)

    def update(self, frame: Row) -> Message:
        kind = frame.get('type')
        payload = row(frame.get('msg'))
        if payload.get('market_ticker') not in self.symbols:
            raise RejectedError('Wrong Kalshi market')
        if self.name == book.CHANNEL and kind in ('orderbook_snapshot', book.CHANNEL):
            return Message(
                self.topic, payload | {'sequence': identifier(frame.get('seq')), 'type': kind}
            )
        if kind != self.name:
            raise RejectedError('Unexpected Kalshi market update')
        if kind == 'trade':
            return Message(self.topic, payload | {'sequence': identifier(frame.get('seq'))})
        return Message(self.topic, payload)


class Market:
    endpoint = ENDPOINT

    def bind(self, login: Login, topic: str, /) -> Channel:
        if not isinstance(login, Identity):
            raise TypeError('Expected Kalshi authentication')
        return Channel(login.auth, topic)


MARKET = Market()


def subscription(pool: Pool, name: str, symbols: tuple[str, ...]) -> tuple[Feed, str]:
    codes = [client.ticker(s) for s in symbols]
    topic = name + ':' + ','.join(sorted(codes))
    return pool.scoped_feed(MARKET, Identity(Session()), topic), topic


def ticker(data: Row) -> Row:
    for key in ('price_dollars', 'yes_bid_dollars', 'yes_ask_dollars'):
        if number(data.get(key)) > 1:
            raise RejectedError('Invalid Kalshi market price')
    for key in (
        'volume_fp',
        'open_interest_fp',
        'yes_bid_size_fp',
        'yes_ask_size_fp',
        'last_trade_size_fp',
    ):
        number(data.get(key))
    return fields(
        data,
        'price_dollars yes_bid_dollars yes_ask_dollars volume_fp open_interest_fp yes_bid_size_fp yes_ask_size_fp last_trade_size_fp',
    )


async def tickers(pool: Pool, req: m.WatchTicker | m.WatchOpenInterest) -> AsyncGenerator[Row]:
    feed, topic = subscription(pool, 'ticker', req.symbols)
    interest = isinstance(req, m.WatchOpenInterest)
    latest: dict[str, Row] = {}
    async with feed.listen(topic) as queue:
        while True:
            msg = await queue.get()
            if isinstance(msg, RejectedError):
                raise msg
            if isinstance(msg, Gap):
                latest.clear()
                yield msg.for_symbols(req.symbols)
                continue
            symbol = text(msg.data.get('market_ticker'))
            stamp = epoch_ms(msg.data.get('ts_ms'))
            value = ticker(msg.data)
            if interest:
                value = {'openInterest': value['open_interest_fp']}
            value['timestamp'] = stamp
            previous = latest.get(symbol)
            if previous and (stamp < epoch_ms(previous['timestamp']) or previous == value):
                continue
            latest[symbol] = value
            yield {
                'type': 'open_interest' if interest else 'ticker',
                'instId': symbol,
                'data': [value.copy()],
                'quantityUnit': 'contract',
                'priceUnit': 'USD',
            }


def execution(data: Row, symbol: str) -> Row:
    if (
        data.get('taker_side') != data.get('taker_outcome_side')
        or type(data.get('is_block_trade')) is not bool
    ):
        raise RejectedError('Inconsistent Kalshi trade')
    if any(number(data.get(k)) > 1 for k in ('yes_price_dollars', 'no_price_dollars')):
        raise RejectedError('Invalid Kalshi trade price')
    return market.trade(data | {'ticker': symbol}, symbol) | {
        'timestamp': epoch_ms(data.get('ts_ms'))
    }


async def trades(pool: Pool, req: m.WatchTrades) -> AsyncGenerator[Row]:
    feed, topic = subscription(pool, 'trade', req.symbols)
    seen = {s: RecentIds() for s in req.symbols}
    last = None
    async with feed.listen(topic) as queue:
        while True:
            msg = await queue.get()
            if isinstance(msg, RejectedError):
                raise msg
            if isinstance(msg, Gap):
                last = None
                yield msg.for_symbols(req.symbols)
                continue
            symbol = text(msg.data.get('market_ticker'))
            seq = identifier(msg.data.get('sequence'))
            if last is not None:
                if seq <= last:
                    continue
                if seq != last + 1:
                    yield Gap('sequence').for_symbols(req.symbols)
            last = seq
            item = execution(msg.data, symbol)
            if not seen[symbol].duplicate(item):
                yield {
                    'type': 'trade',
                    'instId': symbol,
                    'data': [item],
                    'priceUnit': 'USD',
                    'quantityUnit': 'contract',
                    'sequence': str(seq),
                }


async def books(pool: Pool, req: m.WatchOrderBook) -> AsyncGenerator[Row]:
    feed, topic = subscription(pool, book.CHANNEL, req.symbols)
    initial = True
    async with feed.listen(topic, fold=book.update) as queue:
        while True:
            msg = await queue.get()
            if isinstance(msg, RejectedError):
                raise msg
            if isinstance(msg, Gap):
                initial = True
                yield msg.for_symbols(req.symbols)
                continue
            views = row(msg.data['books'])
            targets = tuple(views) if initial else (text(msg.data['changed']),)
            initial = False
            for symbol in targets:
                view = views[symbol]
                if not isinstance(view, book.Book):
                    raise RejectedError('Missing Kalshi market book')
                yield view.report(symbol, req.limit)
