"""Bybit V5 linear and inverse derivatives."""

import re
import time
from decimal import Decimal

from votli.core import models as m
from votli.core.errors import UnsupportedError
from votli.core.rest import Call, decimal_string, fields, one, row, rows
from votli.core.values import Row, epoch_ms, number, positive
from votli.exchanges.bybit.client import category as contract_category
from votli.exchanges.bybit.client import get, records
from votli.products.derivatives import models as dm
from votli.products.derivatives import ratios
from votli.products.market.book import snapshot
from votli.products.market.candles import arrays
from votli.products.market.expiry import calendar, expiry
from votli.products.market.funding import entry
from votli.products.market.interest import observation
from votli.products.market.prints import report, trade
from votli.products.market.windows import inclusive


def normalize(symbol: str, *, quote_currency: str = 'USDT', dated: bool = False) -> str:
    suffix = 'PERP' if quote_currency == 'USDC' else quote_currency
    if dated:
        suffix += '[HMUZ][0-9]{2}' if quote_currency == 'USD' else '-[0-9]{2}[A-Z]{3}[0-9]{2}'
        if quote_currency == 'USDT':
            calendar(symbol.partition('-')[2])
    if not re.fullmatch('[A-Z0-9]{1,32}' + suffix, symbol):
        raise ValueError('Expected a native Bybit symbol for this settlement currency')
    return symbol


async def product(path: str, name: str) -> Row:
    category = contract_category(name)
    result = await get(Call('/v5/market/' + path, {'category': category, 'symbol': name}))
    record = one(records(result, category))
    if result.get('category') != category or record.get('symbol') != name:
        raise ValueError('Bybit instrument mismatch')
    return record


async def instrument(
    symbol: str, *, quote_currency: str = 'USDT', dated: bool = False
) -> dm.Instrument:
    item = await product('instruments-info', symbol)
    return parse_instrument(item, quote_currency=quote_currency, dated=dated)


def parse_instrument(
    item: Row, *, quote_currency: str = 'USDT', dated: bool = False
) -> dm.Instrument:
    symbol = normalize(str(item.get('symbol')), quote_currency=quote_currency, dated=dated)
    inverse = quote_currency == 'USD'
    pair = (symbol[:-3] if inverse else symbol.partition('-')[0]) if dated else symbol
    base = pair[:-3] if inverse else pair[:-4]
    kind = ('Inverse' if inverse else 'Linear') + ('Futures' if dated else 'Perpetual')
    series = 'coin' if inverse else quote_currency.lower()
    code = symbol[-3:] if inverse else symbol.partition('-')[2]
    deadline = expiry(item.get('deliveryTime'), code) if dated else None
    if (
        item.get('contractType') != kind
        or item.get('status') != 'Trading'
        or item.get('baseCoin') != base
        or item.get('quoteCoin') != quote_currency
        or item.get('settleCoin') != (base if inverse else quote_currency)
        or item.get('isPreListing') is not False
        or (not dated and item.get('deliveryTime') != '0')
        or item.get('unifiedMarginTrade') is not True
    ):
        raise UnsupportedError('Expected an active unified Bybit contract', capability='instrument')
    lot = row(item.get('lotSizeFilter'))
    minimum = positive(lot.get('minOrderQty'))
    step = positive(lot.get('qtyStep'))
    return dm.Instrument(
        venue='bybit',
        quote=quote_currency,
        settle=base if inverse else quote_currency,
        product=series + ('_futures' if dated else '_perpetual'),
        expires_at=deadline,
        trading_status='Trading' if dated else None,
        inverse=inverse,
        contract_value_currency='USD' if inverse else None,
        symbol=symbol,
        base=base,
        quantity_unit=m.QuantityUnit.CONTRACT if inverse else m.QuantityUnit.BASE,
        contract_size=Decimal(1) if inverse else None,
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
    return quote(await product('tickers', symbol))


def quote(item: Row) -> Row:
    for key in ('lastPrice', 'markPrice'):
        positive(item.get(key))
    return fields(
        item,
        'symbol lastPrice markPrice indexPrice bid1Price ask1Price fundingRate nextFundingTime',
    ) | {'receivedAt': time.time_ns() // 1_000_000}


async def instruments(*, category: str = 'linear', base: str | None = None) -> list[Row]:
    query: Row = {'limit': 1000}
    if base:
        query['baseCoin'] = base
    return await pages('/v5/market/instruments-info', category, **query)


async def pages(path: str, category: str, **filters: object) -> list[Row]:
    from urllib.parse import unquote

    from votli.core.rest import text

    query = {'category': category, **filters}
    result: list[Row] = []
    seen: set[str] = set()
    for _ in range(100):
        page = await get(Call(path, query))
        if page.get('category') != category:
            raise ValueError('Unexpected Bybit market')
        result.extend(records(page, category))
        raw = page.get('nextPageCursor')
        if raw == '':
            return result
        cursor = unquote(text(raw))
        if cursor in seen:
            raise ValueError('Repeated Bybit market cursor')
        query['cursor'] = cursor
        seen.add(cursor)
    raise ValueError('Bybit market pagination limit reached')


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


async def candles(req: m.GetCandles) -> list[Row]:
    symbol, interval, limit = req.symbol, req.interval, req.limit
    result = await get(
        Call(
            '/v5/market/kline',
            {
                'category': contract_category(symbol),
                'symbol': symbol,
                'interval': INTERVALS[interval],
                'limit': limit,
                **inclusive(req, 'start', 'end'),
            },
        )
    )
    if result.get('symbol') != symbol or result.get('category') != contract_category(symbol):
        raise ValueError('Bybit candle mismatch')
    data = arrays(result.get('list'))
    if contract_category(symbol) == 'inverse':
        for bar in data:
            bar['baseVolume'] = bar['quoteVolume']
            bar['quoteVolume'] = bar['volume']
    return data


async def funding(req: m.GetFundingRate | m.GetFundingRateHistory) -> list[Row]:
    symbol = req.symbol
    if isinstance(req, m.GetFundingRate):
        i = await product('tickers', symbol)
        return [
            entry(i.get('fundingRate'), i.get('nextFundingTime'), 'fundingRate', kind='current')
        ]
    result = await get(
        Call(
            '/v5/market/funding/history',
            {
                'category': contract_category(symbol),
                'symbol': symbol,
                'limit': req.limit,
                **inclusive(req, 'startTime', 'endTime'),
            },
        )
    )
    data = records(result, contract_category(symbol))
    if any(i.get('symbol') != symbol for i in data):
        raise ValueError('Bybit funding contract mismatch')
    return [entry(i.get('fundingRate'), i.get('fundingRateTimestamp'), 'fundingRate') for i in data]


async def book(req: m.GetOrderBook, *, spot: bool = False) -> Row:
    category = 'spot' if spot else contract_category(req.symbol)
    data = await get(
        Call(
            '/v5/market/orderbook', {'category': category, 'symbol': req.symbol, 'limit': req.limit}
        )
    )
    if data.get('s') != req.symbol or data.get('category', category) != category:
        raise ValueError('Unexpected Bybit order book')
    return snapshot(req, data.get('b'), data.get('a'), data.get('ts'), data.get('u'))


async def trades(req: m.GetRecentTrades, *, spot: bool = False) -> Row:
    category = 'spot' if spot else contract_category(req.symbol)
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
    if contract_category(symbol) == 'inverse':
        return observation(
            symbol,
            item.get('symbol'),
            item.get('openInterest'),
            None,
            scope='both_sides',
            baseAmount=item.get('openInterestValue'),
            singleSideOpenInterest=item.get('singleOpenInterest'),
            singleSideBaseAmount=item.get('singleOpenInterestValue'),
        )
    return linear_interest(symbol, item, None)


def linear_interest(symbol: str, item: Row, stamp: int | None) -> Row:
    return observation(
        symbol,
        item.get('symbol'),
        item.get('openInterest'),
        stamp,
        scope='both_sides',
        quoteValue=item.get('openInterestValue'),
        singleSideOpenInterest=item.get('singleOpenInterest'),
        singleSideQuoteValue=item.get('singleOpenInterestValue'),
    )


async def tiers(req: dm.GetPositionTiers, spec: dm.Instrument) -> Row:
    path = '/v5/market/risk-limit'
    category = contract_category(spec.symbol)
    items = await pages(path, category, symbol=req.symbol)
    if not items:
        raise ValueError('Missing Bybit risk limits')
    seen: set[int] = set()
    result: list[Row] = []
    previous = Decimal(0)
    for item in items:
        key, lowest = item.get('id'), item.get('isLowestRisk')
        ceiling = positive(item.get('riskLimitValue'))
        if (
            item.get('symbol') != spec.symbol
            or type(key) is not int
            or key <= 0
            or key in seen
            or type(lowest) is not int
            or lowest != int(not seen)
            or ceiling <= previous
        ):
            raise ValueError('Unexpected Bybit tier')
        seen.add(key)
        previous = ceiling
        tier = fields(item, 'id isLowestRisk riskLimitValue')
        for name in ('initialMargin', 'maintenanceMargin', 'maxLeverage'):
            value = decimal_string(item.get(name))
            positive(value)
            tier[name] = value
        if item.get('mmDeduction') not in ('', None):
            number(item['mmDeduction'])
            tier['mmDeduction'] = item['mmDeduction']
        result.append(tier)
    return {
        'source': path,
        'scope': 'symbol',
        'category': category,
        'tierUnit': spec.settle,
        'data': result,
    }


async def long_short(spec: dm.Instrument, sample: str, period: str, limit: int) -> Row:
    path = '/v5/market/account-ratio'
    category = contract_category(spec.symbol)
    page = await get(
        Call(path, {'category': category, 'symbol': spec.symbol, 'period': period, 'limit': limit})
    )
    items = records(page, category)
    if len(items) > limit or any(v.get('symbol') != spec.symbol for v in items):
        raise ValueError('Wrong Bybit account ratio page')
    data = [
        {'timestamp': epoch_ms(v.get('timestamp'))}
        | ratios.shares(v.get('buyRatio'), v.get('sellRatio'))
        for v in items
    ]
    return ratios.report(
        spec,
        sample,
        period,
        data,
        source=path,
        cohort='all_holders',
        shares_only=True,
    ) | {'category': category, 'hasMore': bool(page.get('nextPageCursor'))}
