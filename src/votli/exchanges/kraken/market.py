"""Map Kraken REST result keys to the requested AssetPairs altname."""

from decimal import Decimal
from typing import TYPE_CHECKING

from votli.core.rest import decimal_string, row, text
from votli.core.values import Row, epoch_ms, positive
from votli.exchanges.kraken.client import public
from votli.products.market.book import snapshot
from votli.products.market.candles import candle
from votli.products.market.prints import report, trade


if TYPE_CHECKING:
    from votli.core import models as m

RETAINED = 720
INTERVALS = {
    '1m': '1',
    '5m': '5',
    '15m': '15',
    '30m': '30',
    '1h': '60',
    '4h': '240',
    '1d': '1440',
    '1w': '10080',
}


async def catalog(symbol: str | None) -> list[Row]:
    reply = await public('AssetPairs', **({'pair': symbol} if symbol else {}))
    return [row(v) | {'nativeKey': key} for key, v in reply.items()]


async def result(method: str, symbol: str, key: str, **params: object) -> object:
    reply = await public(method, pair=symbol, **params)
    if method in ('Trades', 'OHLC'):
        reply.pop('last', None)
    if set(reply) != {key}:
        raise ValueError('Kraken result key mismatch')
    return reply[key]


async def ticker(symbol: str, key: str) -> Row:
    tick = row(await result('Ticker', symbol, key))
    last = tick.get('c')
    if not isinstance(last, list) or not last:
        raise ValueError('Kraken ticker is missing')
    return {'lastPrice': text(last[0])}


async def book(req: m.GetOrderBook, key: str) -> Row:
    data = row(await result('Depth', req.symbol, key, count=req.limit))
    # Per-level timestamps indicate the last update to each level, not snapshot time.
    return snapshot(req, data.get('bids'), data.get('asks'), None)


async def candles(req: m.GetCandles, key: str) -> list[Row]:
    window = req.window()
    params = {'since': window[0] // 1000} if window else {}
    raw = await result('OHLC', req.symbol, key, interval=INTERVALS[req.interval], **params)
    if type(raw) is not list or len(raw) > RETAINED + 1:
        raise ValueError('Missing or oversized Kraken OHLC response')
    # A since cursor at the current opening can return the same live tuple twice.
    if window and len(raw) == 2 and raw[0] == raw[1]:
        raw = raw[1:]
    data = []
    previous = 0
    for index, item in enumerate(raw):
        if not isinstance(item, list) or len(item) != 8:
            raise ValueError('Invalid Kraken candle')
        record = candle([str(item[0]) + '000', *item[1:5], item[6]], quote_at=None)
        stamp = epoch_ms(record['openTime'])
        if stamp <= previous:
            raise ValueError('Unexpected Kraken candle order')
        previous = stamp
        # Kraken always appends the current candle, even outside the requested range.
        closed = index < len(raw) - 1
        if window and not window[0] <= stamp < window[1]:
            if closed and stamp < window[0]:
                raise ValueError('Kraken candle before since cursor')
            continue
        data.append(record | {'vwap': text(item[5]), 'closed': closed})
    return data[-req.limit :]


async def prints(req: m.GetRecentTrades, key: str) -> Row:
    raw = await result('Trades', req.symbol, key, count=req.limit)
    if type(raw) is not list:
        raise ValueError('Missing Kraken trades')
    items = []
    for item in raw:
        if not isinstance(item, list) or len(item) < 7:
            raise ValueError('Malformed Kraken trade')
        seconds = positive(decimal_string(item[2]))
        items.append(
            trade(
                req,
                req.symbol,
                item[6],
                item[0],
                item[1],
                {'b': 'buy', 's': 'sell'}.get(text(item[3])),
                int(seconds * Decimal(1000)),
            )
        )
    return report(req, items)
