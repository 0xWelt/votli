"""Bitget public USDT futures channels."""

import json
from typing import TYPE_CHECKING

from votli.core import models as m
from votli.core.errors import RejectedError, UnsupportedError
from votli.core.rest import invalid, one, row, rows, text, unique
from votli.core.streams import Ack, Gap, Message
from votli.core.values import epoch_ms, positive
from votli.exchanges.bitget import market
from votli.products.market.book import merge_levels, snapshot
from votli.products.market.candles import advance, arrays
from votli.products.market.funding import entry, report
from votli.products.market.interest import observation
from votli.products.market.prices import reference_price
from votli.products.market.prints import RecentIds, trade


if TYPE_CHECKING:
    from collections.abc import AsyncGenerator

    import aiohttp

    from votli.core.streams import Feed
    from votli.core.values import Row


PRODUCT = 'USDT-FUTURES'
INTERVALS = market.INTERVALS | {'6h': '6Hutc', '12h': '12Hutc', '3d': '3Dutc', '1M': '1Mutc'}
DEPTHS = {5: 'books5', 1: 'books1', 15: 'books15', 50: 'books', 100: 'books'}
Ticker = (
    m.WatchTicker | m.WatchMarkPrice | m.WatchIndexPrice | m.WatchOpenInterest | m.WatchFundingRate
)


class Heartbeat:
    control_limit = 240
    control_window = 3600.0
    control_spacing = 0.125
    ping_interval = 30.0

    async def ping(self, socket: aiohttp.ClientWebSocketResponse) -> None:
        await socket.send_str('ping')

    def pong(self, raw: str) -> bool:
        return raw == 'pong'


class Public(Heartbeat):
    endpoint = 'wss://ws.bitget.com/v2/ws/public'

    def control(self, key: str, topic: str, *, subscribe: bool) -> Row:
        return self.control_many(key, (topic,), subscribe=subscribe)

    def control_many(self, _key: str, topics: tuple[str, ...], *, subscribe: bool) -> Row:
        args = []
        for topic in topics:
            channel, symbol = topic.split(':')
            args.append({'instType': PRODUCT, 'channel': channel, 'instId': symbol})
        return {'op': 'subscribe' if subscribe else 'unsubscribe', 'args': args}

    def decode(self, raw: str) -> Ack | Message:
        frame = row(json.loads(raw, object_pairs_hook=unique, parse_constant=invalid))
        event = frame.get('event')
        if event == 'error':
            raise RejectedError('Bitget channel rejected')
        arg = row(frame.get('arg'))
        if arg.get('instType') != PRODUCT:
            raise RejectedError('Unexpected Bitget product')
        topic = text(arg.get('channel')) + ':' + text(arg.get('instId'))
        if event in ('subscribe', 'unsubscribe'):
            return Ack(
                None,
                topic,
                accepted=frame.get('code', '00000') == '00000',
                subscribed=event == 'subscribe',
            )
        if event is not None or frame.get('action') not in ('snapshot', 'update'):
            raise RejectedError('Unexpected Bitget event')
        return Message(topic, frame, buffer_until_ready=True)


PUBLIC = Public()


async def topics(symbols: tuple[str, ...], channel: str) -> dict[str, str]:
    mapping = {channel + ':' + symbol: symbol for symbol in symbols}
    if len(json.dumps(PUBLIC.control_many('', tuple(mapping), subscribe=False)).encode()) > 4096:
        raise UnsupportedError('Oversized Bitget subscription')
    for symbol in symbols:
        await market.instrument(symbol)
    return mapping


async def trades(feed: Feed, req: m.WatchTrades) -> AsyncGenerator[Row]:
    mapping = await topics(req.symbols, 'trade')
    seen = {s: RecentIds() for s in req.symbols}
    async with feed.listen(tuple(mapping)) as queue:
        while True:
            msg = await queue.get()
            if isinstance(msg, RejectedError):
                raise msg
            if isinstance(msg, Gap):
                yield msg.for_symbols(req.symbols)
                continue
            symbol = mapping[msg.topic]
            for item in rows(msg.data.get('data')):
                tick = trade(
                    m.GetRecentTrades(symbol=symbol),
                    item.get('symbol', symbol),
                    item.get('tradeId'),
                    item.get('price'),
                    item.get('size'),
                    item.get('side'),
                    item.get('ts'),
                )
                if not seen[symbol].duplicate(tick):
                    yield {'type': 'trade', 'instId': symbol, 'data': [tick]}


def ticker_event(req: Ticker, symbol: str, item: Row, stamp: int) -> Row:
    if isinstance(req, m.WatchTicker):
        return {'type': 'ticker', 'instId': symbol, 'data': [market.quote(item)]}
    if isinstance(req, m.WatchOpenInterest):
        value = observation(symbol, item.get('symbol'), item.get('holdingAmount'), stamp)
        return {
            'type': 'open_interest',
            'instId': symbol,
            'baseUnit': symbol.removesuffix('USDT'),
            'quoteUnit': 'USDT',
            'data': [value],
        }
    if isinstance(req, m.WatchFundingRate):
        current = entry(
            item.get('fundingRate'), item.get('nextFundingTime'), 'fundingRate', kind='current'
        )
        return report(m.GetFundingRate(symbol=symbol), [current | {'timestamp': stamp}]) | {
            'type': 'funding_rate'
        }
    if isinstance(req, m.WatchMarkPrice):
        return reference_price(m.GetMarkPrice(symbol=symbol), item.get('markPrice'), stamp) | {
            'type': 'mark_price'
        }
    return reference_price(m.GetIndexPrice(symbol=symbol), item.get('indexPrice'), stamp) | {
        'type': 'index_price'
    }


async def tickers(feed: Feed, req: Ticker) -> AsyncGenerator[Row]:
    mapping = await topics(req.symbols, 'ticker')
    latest: dict[str, tuple[int, Row]] = {}
    async with feed.listen(tuple(mapping)) as queue:
        while True:
            msg = await queue.get()
            if isinstance(msg, RejectedError):
                raise msg
            if isinstance(msg, Gap):
                latest.clear()
                yield msg.for_symbols(req.symbols)
                continue
            symbol = mapping[msg.topic]
            item = one(rows(msg.data.get('data')))
            if (
                msg.data.get('action') != 'snapshot'
                or item.get('instId') != symbol
                or item.get('symbol') != symbol
                or item.get('symbolType') != '1'
            ):
                raise ValueError('Unexpected Bitget perpetual ticker')
            stamp = epoch_ms(item.get('ts'))
            prev = latest.get(symbol)
            if prev and (stamp < prev[0] or item == prev[1]):
                continue
            latest[symbol] = (stamp, item)
            yield ticker_event(req, symbol, item, stamp)


def sequence(value: object) -> int:
    raw = str(value)
    if not raw.isascii() or not raw.isdigit() or len(raw) > 20:
        raise ValueError('Invalid Bitget sequence')
    return int(raw)


def depth(previous: Row | None, frame: Row) -> Row | None:
    channel = text(row(frame.get('arg')).get('channel'))
    data = one(rows(frame.get('data')))
    current = sequence(data.get('seq'))
    prior = sequence(data.get('pseq'))
    if channel != 'books':
        if channel not in DEPTHS.values() or frame.get('action') != 'snapshot' or prior:
            raise ValueError('Expected complete Bitget snapshot')
        if previous is not None and sequence(previous['sequence']) >= current:
            return None
    if frame.get('action') == 'snapshot':
        previous = {}
    elif (
        not previous
        or frame.get('action') != 'update'
        or not prior
        or prior != previous.get('sequence')
        or current <= prior
    ):
        raise ValueError('Missing Bitget depth update')
    # Retain all source levels across deltas, even for a shorter display limit.
    limit = 500 if channel == 'books' else int(channel.removeprefix('books'))
    bids = merge_levels(previous.get('bids', []), data.get('bids'), limit, bid=True)
    asks = merge_levels(previous.get('asks', []), data.get('asks'), limit, bid=False)
    if not bids or not asks or positive(bids[0][0]) >= positive(asks[0][0]):
        raise ValueError('Incomplete or crossed Bitget book')
    return {'bids': bids, 'asks': asks, 'sequence': current, 'timestamp': epoch_ms(data.get('ts'))}


async def books(feed: Feed, req: m.WatchOrderBook) -> AsyncGenerator[Row]:
    channel = DEPTHS[req.limit]
    mapping = await topics(req.symbols, channel)
    async with feed.listen(tuple(mapping), fold=depth) as queue:
        while True:
            msg = await queue.get()
            if isinstance(msg, RejectedError):
                raise msg
            if isinstance(msg, Gap):
                yield msg.for_symbols(req.symbols)
                continue
            symbol = mapping[msg.topic]
            view = m.GetOrderBook(symbol=symbol, limit=req.limit)
            data = msg.data
            bids, asks = data['bids'], data['asks']
            assert isinstance(bids, list)
            assert isinstance(asks, list)
            yield snapshot(
                view, bids[: req.limit], asks[: req.limit], data['timestamp'], data['sequence']
            ) | {
                'type': 'book',
                'nativeChannel': channel,
                'baseUnit': symbol.removesuffix('USDT'),
                'quoteUnit': 'USDT',
            }


async def candles(feed: Feed, req: m.WatchCandles) -> AsyncGenerator[Row]:
    mapping = await topics(req.symbols, 'candle' + INTERVALS[req.interval])
    latest: dict[str, Row] = {}
    async with feed.listen(tuple(mapping)) as queue:
        while True:
            msg = await queue.get()
            if isinstance(msg, RejectedError):
                raise msg
            if isinstance(msg, Gap):
                latest.clear()
                yield msg.for_symbols(req.symbols)
                continue
            symbol = mapping[msg.topic]
            for bar in arrays(msg.data.get('data')):
                if advance(latest, symbol, bar):
                    yield {
                        'type': 'candle',
                        'instId': symbol,
                        'interval': req.interval,
                        'baseUnit': symbol.removesuffix('USDT'),
                        'quoteUnit': 'USDT',
                        'data': [bar],
                    }


class Liquidations(Heartbeat):
    endpoint = 'wss://ws.bitget.com/v3/ws/public'
    topic = 'liquidation'
    scope = 'usdt-futures'

    def control(self, key: str, topic: str, *, subscribe: bool) -> Row:
        del key  # The channel acknowledges by topic alone.
        if topic != self.topic:
            raise RejectedError('Unexpected Bitget channel')
        return {
            'op': 'subscribe' if subscribe else 'unsubscribe',
            'args': [{'topic': topic, 'instType': self.scope}],
        }

    def decode(self, raw: str) -> Ack | Message:
        frame = row(json.loads(raw, object_pairs_hook=unique, parse_constant=invalid))
        event = frame.get('event')
        if event == 'error':
            raise RejectedError('Liquidation subscription failed')
        arg = row(frame.get('arg'))
        if arg.get('instType') != self.scope or arg.get('topic') != self.topic or arg.get('symbol'):
            raise RejectedError('Unexpected Bitget liquidation scope')
        if event in ('subscribe', 'unsubscribe'):
            return Ack(
                None,
                self.topic,
                subscribed=event == 'subscribe',
                accepted=frame.get('code', '00000') == '00000',
            )
        if event is not None or frame.get('action') not in ('update', 'snapshot'):
            raise RejectedError('Unexpected Bitget liquidation event')
        return Message(self.topic, frame, buffer_until_ready=True)


LIQUIDATIONS = Liquidations()


async def liquidations(feed: Feed) -> AsyncGenerator[Row]:
    async with feed.listen(LIQUIDATIONS.topic) as queue:
        while True:
            msg = await queue.get()
            if isinstance(msg, RejectedError):
                raise msg
            if isinstance(msg, Gap):
                yield {'type': 'gap', 'nativeScope': LIQUIDATIONS.scope, 'reason': msg.reason}
                continue
            for item in rows(msg.data.get('data')):
                symbol = text(item.get('symbol'))
                if not symbol.endswith('USDT'):
                    continue
                market.normalize(symbol)
                side = item.get('side')
                if side not in ('buy', 'sell'):
                    raise ValueError('Invalid position side')
                positive(item.get('amount'))
                positive(item.get('price'))
                yield {
                    'type': 'liquidation',
                    'instId': symbol,
                    'nativeScope': LIQUIDATIONS.scope,
                    'sampled': True,
                    'timestamp': epoch_ms(msg.data.get('ts')),
                    'data': [
                        {
                            'positionSide': 'long' if side == 'buy' else 'short',
                            'nativePositionSide': side,
                            'price': item['price'],
                            'priceSource': 'price',
                            'quoteAmount': item['amount'],
                            'timestamp': epoch_ms(item.get('ts')),
                        }
                    ],
                }
