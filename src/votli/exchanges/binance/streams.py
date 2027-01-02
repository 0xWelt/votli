"""Native Binance spot public streams."""

import json
from typing import TYPE_CHECKING

from votli.core import models as m
from votli.core.errors import RejectedError
from votli.core.rest import invalid, row, text, unique
from votli.core.streams import Ack, Gap, Message
from votli.core.values import epoch_ms, positive
from votli.products.market.prints import RecentIds, trade


if TYPE_CHECKING:
    from collections.abc import AsyncGenerator

    import aiohttp

    from votli.core.streams import Feed
    from votli.core.values import Row
    from votli.products.spot.base import Spot


class Public:
    endpoint = 'wss://stream.binance.com:443/ws'
    control_limit = 3
    control_window = 1.0

    def control(self, key: str, topic: str, *, subscribe: bool) -> Row:
        return {
            'id': int(key),
            'method': 'SUBSCRIBE' if subscribe else 'UNSUBSCRIBE',
            'params': [topic],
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
        channel = {'trade': 'trade', '24hrTicker': 'ticker'}.get(text(data.get('e')))
        if channel is None:
            raise ValueError('Unexpected Binance event')
        return Message(text(data.get('s')).lower() + '@' + channel, data)

    async def ping(self, socket: aiohttp.ClientWebSocketResponse) -> None:
        # aiohttp handles protocol PING/PONG. Probe idle subscriptions separately.
        await socket.send_json({'method': 'LIST_SUBSCRIPTIONS', 'id': 0})


SPOT = Public()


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
    symbol = request.symbol
    spec = await exchange.instrument(symbol)
    recent = m.GetRecentTrades(symbol=symbol)
    seen = RecentIds()
    async with feed.listen(symbol.lower() + '@trade') as queue:
        while True:
            msg = await queue.get()
            if isinstance(msg, RejectedError):
                raise msg
            if isinstance(msg, Gap):
                yield {'type': 'gap', 'reason': msg.reason, 'instId': symbol}
                continue
            item = parse_trade(recent, msg.data)
            if seen.duplicate(item):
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
    symbol = request.symbol
    spec = await exchange.instrument(symbol)
    previous: Row | None = None
    async with feed.listen(symbol.lower() + '@ticker') as queue:
        while True:
            msg = await queue.get()
            if isinstance(msg, RejectedError):
                raise msg
            if isinstance(msg, Gap):
                previous = None
                yield {'type': 'gap', 'reason': msg.reason, 'instId': symbol}
                continue
            tick = quote(msg.data, symbol)
            if previous is not None and (
                tick == previous or epoch_ms(tick['closeTime']) < epoch_ms(previous['closeTime'])
            ):
                continue
            previous = tick.copy()
            yield {
                'type': 'ticker',
                'instId': symbol,
                'base': spec.base,
                'quote': spec.quote,
                'data': [tick],
            }
