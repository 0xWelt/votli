"""Native Binance spot public streams."""

import asyncio
import json
from dataclasses import dataclass
from typing import TYPE_CHECKING

from votli.core import models as m
from votli.core.errors import RejectedError
from votli.core.rest import invalid, row, text, unique
from votli.core.streams import Ack, Gap, Message
from votli.core.values import epoch_ms, positive
from votli.exchanges.binance import client as api
from votli.products.market.book import merge_levels, snapshot
from votli.products.market.prints import RecentIds, trade


if TYPE_CHECKING:
    from collections.abc import AsyncGenerator

    import aiohttp

    from votli.core.streams import Feed
    from votli.core.values import Row
    from votli.products.spot.base import Spot
    from votli.products.spot.models import Instrument


class Public:
    endpoint = 'wss://stream.binance.com:443/ws'
    control_limit = 3
    control_window = 1.0

    def control(self, key: str, topic: str, *, subscribe: bool) -> Row:
        return self.control_many(key, (topic,), subscribe=subscribe)

    def control_many(self, key: str, topics: tuple[str, ...], *, subscribe: bool) -> Row:
        return {
            'id': int(key),
            'method': 'SUBSCRIBE' if subscribe else 'UNSUBSCRIBE',
            'params': list(topics),
        }

    def decode(self, raw: str) -> Ack | Message | None:
        data = row(json.loads(raw, object_pairs_hook=unique, parse_constant=invalid))
        if 'id' in data:
            key = data['id']
            if type(key) is not int:
                raise ValueError('Unrecognized Binance request ID')
            if key == 0 and isinstance(data.get('result'), list):
                return None
            return Ack(
                str(key),
                accepted='code' not in data and 'result' in data and data['result'] is None,
            )
        return self.push(data)

    def push(self, data: Row) -> Message:
        channel = {'trade': 'trade', '24hrTicker': 'ticker', 'depthUpdate': 'depth@100ms'}.get(
            text(data.get('e'))
        )
        if channel is None:
            raise ValueError('Unexpected Binance event')
        return Message(text(data.get('s')).lower() + '@' + channel, data)

    async def ping(self, socket: aiohttp.ClientWebSocketResponse) -> None:
        # aiohttp handles protocol PING/PONG. Probe idle subscriptions separately.
        await socket.send_json({'method': 'LIST_SUBSCRIPTIONS', 'id': 0})


SPOT = Public()


def update_id(value: object) -> int:
    if type(value) is not int or value < 0:
        raise ValueError('Invalid Binance sequence or trade ID')
    return value


@dataclass
class Depth:
    last: int
    bids: list[list[str]]
    asks: list[list[str]]

    @classmethod
    async def start(cls, symbol: str, first: int) -> Depth:
        for attempt in range(3):
            if attempt:
                await asyncio.sleep(attempt)
            data = api.row(await api.get(api.SPOT_DEPTH, symbol=symbol, limit=5000))
            if data.get('symbol', symbol) != symbol:
                raise ValueError('Unrelated depth snapshot')
            last = update_id(data.get('lastUpdateId'))
            if last >= first:
                return cls(
                    last,
                    merge_levels([], data.get('bids'), 5000, bid=True),
                    merge_levels([], data.get('asks'), 5000, bid=False),
                )
        raise ValueError('Depth snapshot did not reach the buffered updates')

    def apply(self, req: m.GetOrderBook, frame: Row) -> Row | None:
        first, final = update_id(frame.get('U')), update_id(frame.get('u'))
        if first > final or first > self.last + 1:
            raise ValueError('Missing depth updates')
        if final <= self.last:
            return None
        bids = merge_levels(self.bids, frame.get('b'), 5000, bid=True)
        asks = merge_levels(self.asks, frame.get('a'), 5000, bid=False)
        view = snapshot(req, bids[: req.limit], asks[: req.limit], epoch_ms(frame.get('E')), final)
        if 'warning' in view:
            raise ValueError('Unusable spot book')
        self.bids, self.asks, self.last = bids, asks, final
        return view


async def instruments(exchange: Spot, request: m.PublicWatch) -> dict[str, Instrument]:
    if isinstance(request.symbol, str):
        return {request.symbol: await exchange.instrument(request.symbol)}
    info = await api.get(api.SPOT_INFO, symbols=json.dumps(request.symbols, separators=(',', ':')))
    data = [exchange.parse(r) for r in api.rows(api.row(info).get('symbols'))]
    specs = {spec.symbol: spec for spec in data}
    if len(data) != len(specs) or specs.keys() != set(request.symbols):
        raise ValueError('Binance returned different subscription symbols')
    return specs


def topics(request: m.PublicWatch, channel: str) -> tuple[str, ...]:
    return tuple(symbol.lower() + '@' + channel for symbol in request.symbols)


async def book(feed: Feed, exchange: Spot, request: m.WatchOrderBook) -> AsyncGenerator[Row]:
    specs = await instruments(exchange, request)
    depths: dict[str, Depth] = {}
    failures = dict.fromkeys(request.symbols, 0)
    async with feed.listen(topics(request, 'depth@100ms')) as queue:
        while True:
            msg = await queue.get()
            if isinstance(msg, RejectedError):
                raise msg
            if isinstance(msg, Gap):
                depths.clear()
                yield msg.for_symbols(request.symbols)
                continue
            symbol = msg.topic.partition('@')[0].upper()
            spec = specs[symbol]
            req = m.GetOrderBook(symbol=symbol, limit=request.limit)
            depth = depths.get(symbol)
            if msg.data.get('s') != symbol:
                raise ValueError('Unrelated depth')
            if depth is None:
                generation = queue.generation
                if failures[symbol]:
                    await asyncio.sleep(failures[symbol])
                initial = await Depth.start(symbol, update_id(msg.data.get('U')))
                if queue.generation != generation:
                    continue
                depths[symbol] = depth = initial
            try:
                view = depth.apply(req, msg.data)
            except ValueError:
                depths.pop(symbol, None)
                failures[symbol] += 1
                yield {'type': 'gap', 'reason': 'resync', 'instId': symbol}
                if failures[symbol] >= 3:
                    raise ValueError('Could not synchronize the order book') from None
                continue
            if view is not None:
                failures[symbol] = 0
                yield view | {
                    'type': 'book',
                    'quantityUnit': 'base',
                    'baseUnit': spec.base,
                    'quoteUnit': spec.quote,
                }


def parse_trade(req: m.GetRecentTrades, item: Row) -> Row:
    maker = item.get('m')
    identifier = item.get('t')
    if type(maker) is not bool or type(identifier) is not int or identifier < 0:
        raise ValueError('Invalid spot trade')
    return trade(
        req,
        item.get('s'),
        identifier,
        item.get('p'),
        item.get('q'),
        'sell' if maker else 'buy',
        item.get('T'),
    )


async def trades(feed: Feed, exchange: Spot, request: m.WatchTrades) -> AsyncGenerator[Row]:
    specs = await instruments(exchange, request)
    seen = {symbol: RecentIds() for symbol in request.symbols}
    async with feed.listen(topics(request, 'trade')) as queue:
        while True:
            msg = await queue.get()
            if isinstance(msg, RejectedError):
                raise msg
            if isinstance(msg, Gap):
                yield msg.for_symbols(request.symbols)
                continue
            symbol = msg.topic.partition('@')[0].upper()
            spec = specs[symbol]
            item = parse_trade(m.GetRecentTrades(symbol=symbol), msg.data)
            if seen[symbol].duplicate(item):
                continue
            yield {
                'type': 'trade',
                'instId': symbol,
                'data': [item],
                'quantityUnit': 'base',
                'baseUnit': spec.base,
                'quoteUnit': spec.quote,
            }


def quote(item: Row, symbol: str) -> Row:
    if item.get('s') != symbol:
        raise ValueError('Unrelated Binance quote')
    for field in ('c', 'b', 'a'):
        positive(item.get(field))
    return {
        'lastPrice': item['c'],
        'bidPrice': item['b'],
        'askPrice': item['a'],
        'closeTime': epoch_ms(item.get('C')),
    }


async def ticker(feed: Feed, exchange: Spot, request: m.WatchTicker) -> AsyncGenerator[Row]:
    specs = await instruments(exchange, request)
    latest: dict[str, Row] = {}
    async with feed.listen(topics(request, 'ticker')) as queue:
        while True:
            msg = await queue.get()
            if isinstance(msg, RejectedError):
                raise msg
            if isinstance(msg, Gap):
                latest.clear()
                yield msg.for_symbols(request.symbols)
                continue
            symbol = msg.topic.partition('@')[0].upper()
            spec = specs[symbol]
            previous = latest.get(symbol)
            tick = quote(msg.data, symbol)
            if previous is not None and (
                tick == previous or epoch_ms(tick['closeTime']) < epoch_ms(previous['closeTime'])
            ):
                continue
            latest[symbol] = tick.copy()
            yield {
                'type': 'ticker',
                'instId': symbol,
                'base': spec.base,
                'quote': spec.quote,
                'data': [tick],
            }
