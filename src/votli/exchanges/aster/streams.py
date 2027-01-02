"""Aster V3 public streams. Validate the catalog before subscribing."""

from typing import TYPE_CHECKING

from votli.core import models as m
from votli.core.errors import RejectedError, UnsupportedError
from votli.core.streams import Gap
from votli.core.values import epoch_ms
from votli.exchanges.aster import market
from votli.products.market import combined
from votli.products.market.prints import RecentIds


if TYPE_CHECKING:
    from collections.abc import AsyncGenerator

    from votli.core.streams import Feed
    from votli.core.values import Row

Reference = combined.Reference
PERP_VIEWS = (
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
