"""Public linear perpetual contract data."""

import re
import time

from votli import models as m
from votli.cex.book import snapshot
from votli.cex.bybit.client import get, records
from votli.cex.candles import arrays
from votli.cex.common import Row, positive
from votli.cex.funding import entry
from votli.cex.interest import observation
from votli.cex.prints import report, trade
from votli.cex.rest import Call, fields, one, row, rows
from votli.cex.runtime import UnsupportedError


def normalize(symbol: str, *, settle: str = 'USDT') -> str:
    suffix = 'PERP' if settle == 'USDC' else 'USDT'
    if not re.fullmatch('[A-Z0-9]{1,32}' + suffix, symbol):
        raise ValueError('Expected a native Bybit symbol for this settlement currency')
    return symbol


async def product(path: str, name: str) -> Row:
    result = await get(Call('/v5/market/' + path, {'category': 'linear', 'symbol': name}))
    record = one(records(result))
    if result.get('category') != 'linear' or record.get('symbol') != name:
        raise ValueError('Bybit instrument mismatch')
    return record


async def instrument(symbol: str, *, settle: str = 'USDT') -> m.Instrument:
    item = await product('instruments-info', symbol)
    return parse_instrument(item, settle=settle)


def parse_instrument(item: Row, *, settle: str = 'USDT') -> m.Instrument:
    symbol = normalize(str(item.get('symbol')), settle=settle)
    if (
        item.get('contractType') != 'LinearPerpetual'
        or item.get('status') != 'Trading'
        or item.get('baseCoin') != symbol[:-4]
        or item.get('quoteCoin') != settle
        or item.get('settleCoin') != settle
        or item.get('isPreListing') is not False
        or item.get('deliveryTime') != '0'
        or item.get('unifiedMarginTrade') is not True
    ):
        raise UnsupportedError(
            'Expected an active unified Bybit perpetual', capability='instrument'
        )
    lot = row(item.get('lotSizeFilter'))
    minimum = positive(lot.get('minOrderQty'))
    step = positive(lot.get('qtyStep'))
    return m.Instrument(
        venue='bybit',
        quote=settle,
        settle=settle,
        product=settle.lower() + '_perpetual',
        symbol=symbol,
        base=symbol[:-4],
        quantity_unit=m.QuantityUnit.BASE,
        contract_size=None,
        price_tick=positive(row(item.get('priceFilter')).get('tickSize')),
        minimum=minimum,
        step=step,
        limit_max=positive(lot.get('maxOrderQty')),
        market_min=minimum,
        market_step=step,
        market_max=positive(lot.get('maxMktOrderQty')),
        min_notional=positive(lot.get('minNotionalValue')),
    )


async def ticker(symbol: str) -> Row:
    item = await product('tickers', symbol)
    for key in ('lastPrice', 'markPrice'):
        positive(item.get(key))
    return fields(
        item,
        'symbol lastPrice markPrice indexPrice bid1Price ask1Price fundingRate nextFundingTime',
    ) | {'receivedAt': time.time_ns() // 1_000_000}


async def instruments() -> list[Row]:
    from urllib.parse import unquote

    from votli.cex.rest import text

    query: Row = {'category': 'linear', 'limit': 1000}
    result: list[Row] = []
    seen: set[str] = set()
    for _ in range(100):
        page = await get(Call('/v5/market/instruments-info', query))
        if page.get('category') != 'linear':
            raise ValueError('Unexpected Bybit market')
        result.extend(records(page))
        raw = page.get('nextPageCursor')
        if raw == '':
            return result
        cursor = unquote(text(raw))
        if cursor in seen:
            raise ValueError('Repeated instrument cursor')
        query['cursor'] = cursor
        seen.add(cursor)
    raise ValueError('Instrument pagination limit reached')


async def reference(symbol: str, *, index: bool) -> tuple[object, object]:
    item = await product('tickers', symbol)
    return item.get('indexPrice' if index else 'markPrice'), None


INTERVALS = {
    '1m': '1',
    '3m': '3',
    '5m': '5',
    '15m': '15',
    '30m': '30',
    '1h': '60',
    '2h': '120',
    '4h': '240',
    '6h': '360',
    '12h': '720',
    '1d': 'D',
    '1w': 'W',
}


async def candles(symbol: str, interval: str, limit: int) -> list[Row]:
    result = await get(
        Call(
            '/v5/market/kline',
            {
                'category': 'linear',
                'symbol': symbol,
                'interval': INTERVALS[interval],
                'limit': limit,
            },
        )
    )
    if result.get('symbol') != symbol or result.get('category') != 'linear':
        raise ValueError('Bybit candle mismatch')
    return arrays(result.get('list'))


async def funding(symbol: str, limit: int | None) -> list[Row]:
    if limit is None:
        i = await product('tickers', symbol)
        return [
            entry(i.get('fundingRate'), i.get('nextFundingTime'), 'fundingRate', kind='current')
        ]
    result = await get(
        Call('/v5/market/funding/history', {'category': 'linear', 'symbol': symbol, 'limit': limit})
    )
    data = records(result)
    if any(i.get('symbol') != symbol for i in data):
        raise ValueError('Bybit funding contract mismatch')
    return [entry(i.get('fundingRate'), i.get('fundingRateTimestamp'), 'fundingRate') for i in data]


async def book(req: m.GetOrderBook, *, spot: bool = False) -> Row:
    category = 'spot' if spot else 'linear'
    data = await get(
        Call(
            '/v5/market/orderbook', {'category': category, 'symbol': req.symbol, 'limit': req.limit}
        )
    )
    if data.get('s') != req.symbol or data.get('category', category) != category:
        raise ValueError('Unexpected Bybit order book')
    return snapshot(req, data.get('b'), data.get('a'), data.get('ts'), data.get('u'))


async def trades(req: m.GetRecentTrades, *, spot: bool = False) -> Row:
    category = 'spot' if spot else 'linear'
    result = await get(
        Call(
            '/v5/market/recent-trade',
            {'category': category, 'symbol': req.symbol, 'limit': req.limit},
        )
    )
    if result.get('category') != category:
        raise ValueError('Unexpected Bybit trade category')
    return report(
        req,
        [
            trade(
                req,
                i.get('symbol'),
                i.get('execId'),
                i.get('price'),
                i.get('size'),
                i.get('side'),
                i.get('time'),
            )
            for i in rows(result.get('list'))
        ],
    )


async def interest(symbol: str) -> Row:
    item = await product('tickers', symbol)
    return observation(
        symbol,
        item.get('symbol'),
        item.get('openInterest'),
        None,
        scope='both_sides',
        quoteValue=item.get('openInterestValue'),
        singleSideOpenInterest=item.get('singleOpenInterest'),
        singleSideQuoteValue=item.get('singleOpenInterestValue'),
    )
