"""Aster V3 public streams. Validate the catalog before subscribing."""

from typing import TYPE_CHECKING

from votli.core import models as m
from votli.core.errors import RejectedError, UnsupportedError
from votli.core.rest import row
from votli.core.streams import Gap
from votli.core.values import epoch_ms
from votli.exchanges.aster import market
from votli.products.market import combined
from votli.products.market.book import snapshot
from votli.products.market.candles import advance
from votli.products.market.prints import RecentIds


if TYPE_CHECKING:
    from collections.abc import AsyncGenerator

    from votli.core.streams import Feed
    from votli.core.values import Row

Reference = combined.Reference
DEPTHS = (5, 10, 20)
BOOK_VIEW = ((m.WatchOrderBook, 1500),)
PERP_VIEWS = (
    *BOOK_VIEW,
    (m.WatchTicker, 2000),
    (m.WatchMarkPrice, 2500),
    (m.WatchIndexPrice, 2500),
    (m.WatchFundingRate, 2500),
)
SPOT = combined.Combined('wss://sstream.asterdex.com/stream')
FUTURES = combined.Combined('wss://fstream.asterdex.com/stream')


async def channels(
    symbols: tuple[str, ...], product: str, channel: str
) -> dict[str, market.Instrument]:
    entries, _, _ = await market.universe(product=product)
    catalog = {item['symbol']: item for item in entries}
    result = {}
    for symbol in symbols:
        topic = market.token(symbol).lower() + '@' + channel
        if symbol not in catalog or topic in result:
            raise UnsupportedError('Unknown or ambiguous Aster instrument', capability='symbol')
        result[topic] = market.parse(catalog[symbol], product=product)
    return result


def validate(data: Row, symbol: str, event: str) -> int:
    if data.get('e') != event or data.get('s') != symbol:
        raise RejectedError('Wrong Aster stream event or symbol')
    return epoch_ms(data.get('E'))


async def trades(feed: Feed, req: m.WatchTrades, *, product: str) -> AsyncGenerator[Row]:
    kind = 'trade' if product == 'spot' else 'aggTrade'
    topics = await channels(req.symbols, product, kind)
    seen = {topic: RecentIds() for topic in topics}
    async with feed.listen(tuple(topics)) as queue:
        while True:
            msg = await queue.get()
            if isinstance(msg, RejectedError):
                raise msg
            if isinstance(msg, Gap):
                yield msg.for_symbols(req.symbols)
                continue
            spec = topics[msg.topic]
            validate(msg.data, spec.symbol, kind)
            item = (
                combined.parse_trade(m.GetRecentTrades(symbol=spec.symbol), msg.data)
                if product == 'spot'
                else combined.aggregate(spec.symbol, msg.data)
            )
            if not seen[msg.topic].duplicate(item):
                yield {
                    'type': 'trade',
                    'instId': spec.symbol,
                    'baseUnit': spec.base,
                    'quoteUnit': spec.quote,
                    'quantityUnit': spec.quantity_unit,
                    'data': [item],
                }


async def references(feed: Feed, req: Reference, *, product: str) -> AsyncGenerator[Row]:
    topics = await channels(req.symbols, product, 'markPrice@1s')
    latest: dict[str, int] = {}
    async with feed.listen(tuple(topics)) as queue:
        while True:
            msg = await queue.get()
            if isinstance(msg, RejectedError):
                raise msg
            if isinstance(msg, Gap):
                latest.clear()
                yield msg.for_symbols(req.symbols)
                continue
            spec = topics[msg.topic]
            stamp = validate(msg.data, spec.symbol, 'markPriceUpdate')
            if stamp <= latest.get(msg.topic, 0):
                continue
            latest[msg.topic] = stamp
            yield combined.reference(req, spec.symbol, msg.data, stamp)


async def tickers(feed: Feed, req: m.WatchTicker, *, product: str) -> AsyncGenerator[Row]:
    topics = await channels(req.symbols, product, 'ticker')
    latest: dict[str, Row] = {}
    async with feed.listen(tuple(topics)) as queue:
        while True:
            msg = await queue.get()
            if isinstance(msg, RejectedError):
                raise msg
            if isinstance(msg, Gap):
                latest.clear()
                yield msg.for_symbols(req.symbols)
                continue
            spec = topics[msg.topic]
            data = msg.data
            stamp = validate(data, spec.symbol, '24hrTicker')
            start, end = combined.rolling_window(data)
            tick: Row = {
                'type': 'ticker',
                'instId': spec.symbol,
                'last': data['c'],
                'ts': end,
                'openPrice': data['o'],
                'highPrice': data['h'],
                'lowPrice': data['l'],
                'volume': data['v'],
                'quoteVolume': data['q'],
                'openTime': start,
            }
            previous = latest.get(msg.topic)
            if previous and (end < epoch_ms(previous['ts']) or tick == previous):
                continue
            latest[msg.topic] = tick
            yield tick | {'pushedAt': stamp}


def top(req: m.GetOrderBook, frame: Row, last: int, *, cash: bool) -> Row:
    # Spot documents bids/asks. Its live combined stream also uses the short keys.
    long_keys = 'bids' in frame or 'asks' in frame
    if long_keys and (not cash or 'a' in frame or 'b' in frame):
        raise RejectedError('Unexpected Aster book fields')
    book = snapshot(
        req,
        frame.get('bids' if long_keys else 'b'),
        frame.get('asks' if long_keys else 'a'),
        epoch_ms(frame.get('T')),
        last,
    )
    if 'warning' in book:
        raise RejectedError('Unusable Aster depth')
    return book


async def books(feed: Feed, req: m.WatchOrderBook, *, product: str) -> AsyncGenerator[Row]:
    topics = await channels(req.symbols, product, f'depth{req.limit}@100ms')
    latest: dict[str, int] = {}
    async with feed.listen(tuple(topics)) as queue:
        while True:
            msg = await queue.get()
            if isinstance(msg, RejectedError):
                raise msg
            if isinstance(msg, Gap):
                latest.clear()
                yield msg.for_symbols(req.symbols)
                continue
            spec = topics[msg.topic]
            frame = msg.data
            stamp = validate(frame, spec.symbol, 'depthUpdate')
            last = combined.update_id(frame.get('u'))
            prior = combined.update_id(frame.get('pu'))
            if combined.update_id(frame.get('U')) > last:
                raise RejectedError('Reversed Aster depth sequence')
            previous = latest.get(spec.symbol)
            if previous is not None and last <= previous:
                continue
            read = m.GetOrderBook(symbol=spec.symbol, limit=req.limit)
            book = top(read, frame, last, cash=product == 'spot')
            if previous is not None and prior != previous:
                yield {'type': 'gap', 'reason': 'sequence', 'instId': spec.symbol}
            latest[spec.symbol] = last
            yield book | {
                'type': 'book',
                'pushedAt': stamp,
                'baseUnit': spec.base,
                'quoteUnit': spec.quote,
                'quantityUnit': spec.quantity_unit,
            }


async def candles(feed: Feed, req: m.WatchCandles, *, product: str) -> AsyncGenerator[Row]:
    topics = await channels(req.symbols, product, 'kline_' + req.interval)
    latest: dict[str, Row] = {}
    stamps: dict[str, int] = {}
    async with feed.listen(tuple(topics)) as queue:
        while True:
            msg = await queue.get()
            if isinstance(msg, RejectedError):
                raise msg
            if isinstance(msg, Gap):
                latest.clear()
                stamps.clear()
                yield msg.for_symbols(req.symbols)
                continue
            spec = topics[msg.topic]
            stamp = validate(msg.data, spec.symbol, 'kline')
            if stamp < stamps.get(spec.symbol, 0):
                continue
            current = combined.kline(msg.data, spec.symbol, req.interval, stamp)
            stamps[spec.symbol] = stamp
            if advance(latest, spec.symbol, current):
                yield {
                    'type': 'candle',
                    'instId': spec.symbol,
                    'interval': req.interval,
                    'baseUnit': spec.base,
                    'quoteUnit': spec.quote,
                    'data': [current],
                }


async def liquidations(
    feed: Feed, req: m.WatchLiquidations, *, product: str
) -> AsyncGenerator[Row]:
    topics = await channels(req.symbols, product, 'forceOrder')
    async with feed.listen(tuple(topics)) as queue:
        while True:
            msg = await queue.get()
            if isinstance(msg, RejectedError):
                raise msg
            if isinstance(msg, Gap):
                yield msg.for_symbols(req.symbols) | {'nativeScope': 'symbols'}
                continue
            spec = topics[msg.topic]
            order = row(msg.data.get('o'))
            if msg.data.get('e') != 'forceOrder' or order.get('s') != spec.symbol:
                raise RejectedError('Wrong Aster liquidation channel')
            yield {
                'type': 'liquidation',
                'instId': spec.symbol,
                'nativeScope': 'symbols',
                'sampled': True,
                'samplingIntervalMs': 1000,
                'timestamp': epoch_ms(msg.data.get('E')),
                'baseUnit': spec.base,
                'quoteUnit': spec.quote,
                'quantityUnit': spec.quantity_unit,
                'data': [combined.forced_order(order)],
            }
