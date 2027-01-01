"""Advanced Trade public data. No credentials or portfolio selectors."""

import time
from datetime import datetime
from typing import TYPE_CHECKING, Literal

from votli.core.rest import rows, text
from votli.exchanges.coinbase.client import public
from votli.products.market.book import snapshot
from votli.products.market.candles import candle
from votli.products.market.prints import report, trade


if TYPE_CHECKING:
    from votli.core import models as m
    from votli.core.values import Row

INTERVALS = {
    '1m': 'ONE_MINUTE',
    '5m': 'FIVE_MINUTE',
    '15m': 'FIFTEEN_MINUTE',
    '30m': 'THIRTY_MINUTE',
    '1h': 'ONE_HOUR',
    '2h': 'TWO_HOUR',
    '4h': 'FOUR_HOUR',
    '6h': 'SIX_HOUR',
    '1d': 'ONE_DAY',
}


def milliseconds(value: object) -> int:
    dt = datetime.fromisoformat(text(value))
    if dt.tzinfo is None:
        raise ValueError('Missing trade timezone')
    return int(dt.timestamp()) * 1000 + dt.microsecond // 1000


async def catalog(
    symbol: str | None, *, product_type: Literal['SPOT', 'FUTURE'] = 'SPOT'
) -> list[Row]:
    if symbol:
        return [await public('products/' + symbol)]
    data: list[Row] = []
    for _ in range(20):
        reply = await public('products', product_type=product_type, limit=1000, offset=len(data))
        items = rows(reply.get('products'))
        data.extend(items)
        pagination = reply.get('pagination')
        if isinstance(pagination, dict) and pagination.get('has_next') is False:
            return data
        if len(items) < 1000 and not pagination:
            return data
        if not items:
            break
    raise ValueError('Incomplete Coinbase product catalog')


def levels(raw: object) -> list[list[object]]:
    return [[i.get('price'), i.get('size')] for i in rows(raw)]


async def book(req: m.GetOrderBook) -> Row:
    from votli.core.rest import row

    item = row(
        (await public('product_book', product_id=req.symbol, limit=req.limit)).get('pricebook')
    )
    if item.get('product_id') != req.symbol:
        raise ValueError('Coinbase order book symbol mismatch')
    return snapshot(
        req, levels(item.get('bids')), levels(item.get('asks')), milliseconds(item.get('time'))
    )


async def prints(req: m.GetRecentTrades, *, exchange: str | None = None) -> Row:
    data = await public(f'products/{req.symbol}/ticker', limit=req.limit)
    items = rows(data.get('trades'))
    if exchange is not None and any(i.get('exchange') != exchange for i in items):
        raise ValueError('Coinbase trading venue mismatch')
    # Coinbase reports the maker side, whereas Votli reports the aggressor.
    return report(
        req,
        [
            trade(
                req,
                i.get('product_id'),
                i.get('trade_id'),
                i.get('price'),
                i.get('size'),
                {'BUY': 'sell', 'SELL': 'buy'}.get(text(i.get('side'))),
                milliseconds(i.get('time')),
            )
            for i in items
        ],
    )


async def candles(req: m.GetCandles) -> list[Row]:
    if window := req.window():
        start, end = window[0] // 1000, (window[1] - 1) // 1000
    else:
        seconds = int(req.interval[:-1]) * {'m': 60, 'h': 3600, 'd': 86400}[req.interval[-1]]
        end = int(time.time())
        start = end // seconds * seconds - (req.limit - 1) * seconds
    data = await public(
        f'products/{req.symbol}/candles',
        start=start,
        end=max(start + 1, end),
        granularity=INTERVALS[req.interval],
        limit=req.limit,
    )
    return [
        candle(
            [
                text(i.get('start')) + '000',
                *[i.get(key) for key in ('open', 'high', 'low', 'close', 'volume')],
            ],
            quote_at=None,
        )
        for i in rows(data.get('candles'))
    ]
