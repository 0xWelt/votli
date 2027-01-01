"""Aster V3 instrument filters and public prices."""

import re
from decimal import Decimal
from typing import Literal

from votli.core import models as m
from votli.core.rest import fields, one, recent_limit, row, rows, text
from votli.core.values import Row, epoch_ms, positive
from votli.exchanges.aster.client import public
from votli.products.market import candles, funding, prints, windows
from votli.products.market.book import snapshot
from votli.products.market.prices import reference_price


FUNDING_LIMIT = 1000
DEPTHS = (5, 10, 20, 50, 100, 500, 1000)
INTERVALS = (
    '1m',
    '3m',
    '5m',
    '15m',
    '30m',
    '1h',
    '2h',
    '4h',
    '6h',
    '8h',
    '12h',
    '1d',
    '3d',
    '1w',
    '1M',
)


class Instrument(m.Pair):
    venue: str = 'aster'
    quantity_unit: Literal['base'] = 'base'
    settle: str | None
    price_tick: Decimal
    price_min: Decimal
    price_max: Decimal
    minimum: Decimal
    limit_max: Decimal
    step: Decimal
    market_min: Decimal
    market_max: Decimal
    market_step: Decimal
    min_notional: Decimal
    max_notional: Decimal | None
    order_types: tuple[str, ...]
    time_in_force: tuple[str, ...]


def labels(value: object) -> tuple[str, ...]:
    if not isinstance(value, list) or not value:
        raise ValueError('Missing instrument rules')
    return tuple(text(v) for v in value)


def token(name: object) -> str:
    raw = text(name)
    if not re.fullmatch(r'[a-zA-Z0-9\u3400-\u9fff]{1,64}', raw):
        raise ValueError('Invalid Aster symbol')
    return raw


PERPETUALS = {'usdt_perpetual': 'USDT', 'usdc_perpetual': 'USDC'}


def eligible(item: Row, *, product: str) -> bool:
    if item.get('status') != 'TRADING':
        return False
    if product == 'spot':
        return 'contractType' not in item and 'marginAsset' not in item
    return (
        item.get('contractType') == 'PERPETUAL'
        and product in PERPETUALS
        and item.get('quoteAsset') == item.get('marginAsset') == PERPETUALS[product]
    )


def parse(item: Row, *, product: str) -> Instrument:
    cash = product == 'spot'
    name = token(item.get('symbol'))
    base = token(item.get('baseAsset'))
    quote = token(item.get('quoteAsset'))
    if name != base + quote or base == quote or not eligible(item, product=product):
        raise ValueError('Wrong native pair or contract')
    rules = rows(item.get('filters'))
    indexed = {text(i.get('filterType')): i for i in rules}
    if len(indexed) != len(rules):
        raise ValueError('Duplicate instrument filters')
    price = row(indexed.get('PRICE_FILTER'))
    lot = row(indexed.get('LOT_SIZE'))
    market = row(indexed.get('MARKET_LOT_SIZE'))
    floor = row(indexed.get('MIN_NOTIONAL'))
    minimum = positive(floor.get('minNotional' if cash else 'notional'))
    ceiling = None
    if cash:
        limits = row(indexed.get('NOTIONAL'))
        if minimum != positive(limits.get('minNotional')):
            raise ValueError('Conflicting minimum notional')
        if 'maxNotional' in limits:
            ceiling = positive(limits['maxNotional'])
        if 'MAX_NOTIONAL' in indexed:
            maximum = positive(indexed['MAX_NOTIONAL'].get('maxNotional'))
            if ceiling is not None and ceiling != maximum:
                raise ValueError('Conflicting maximum notional')
            ceiling = maximum
    spec = Instrument(
        product=product,
        symbol=name,
        base=base,
        quote=quote,
        settle=None if cash else quote,
        price_tick=positive(price.get('tickSize')),
        price_min=positive(price.get('minPrice')),
        price_max=positive(price.get('maxPrice')),
        minimum=positive(lot.get('minQty')),
        limit_max=positive(lot.get('maxQty')),
        step=positive(lot.get('stepSize')),
        market_min=positive(market.get('minQty')),
        market_max=positive(market.get('maxQty')),
        market_step=positive(market.get('stepSize')),
        min_notional=minimum,
        max_notional=ceiling,
        order_types=labels(item.get('orderTypes')),
        time_in_force=labels(item.get('timeInForce')),
    )
    if (
        spec.price_max < spec.price_min
        or spec.limit_max < spec.minimum
        or spec.market_max < spec.market_min
        or (ceiling is not None and ceiling < minimum)
    ):
        raise ValueError('Inconsistent instrument bounds')
    return spec


async def universe(*, product: str) -> tuple[list[Row], int, int]:
    catalog = row(await public('exchangeInfo', cash=product == 'spot'))
    source = rows(catalog.get('symbols'))
    items = [item for item in source if eligible(item, product=product)]
    unavailable = sum(item.get('status') != 'TRADING' for item in source)
    if len({token(v.get('symbol')) for v in items}) != len(items):
        raise ValueError('Ambiguous Aster symbol')
    return items, unavailable, len(source) - len(items) - unavailable


async def instrument(symbol: str, *, product: str) -> Instrument:
    token(symbol)
    items, _, _ = await universe(product=product)
    return parse(one([item for item in items if item['symbol'] == symbol]), product=product)


async def trading_instrument(symbol: str, *, cash: bool) -> Instrument:
    """Private routes use the original cash or USDT contract scope."""
    return await instrument(symbol, product='spot' if cash else 'usdt_perpetual')


def match(data: object, symbol: str) -> Row:
    item = row(data)
    if item.get('symbol') != symbol:
        raise ValueError('Aster symbol mismatch')
    return item


async def depth(req: m.GetOrderBook, *, cash: bool) -> Row:
    if req.limit not in DEPTHS:
        raise ValueError('Choose a native depth')
    data = row(await public('depth', cash=cash, symbol=req.symbol, limit=req.limit))
    if data.get('symbol', req.symbol) != req.symbol:
        raise ValueError('Incorrect book symbol')
    return snapshot(
        req,
        data.get('bids'),
        data.get('asks'),
        data.get('T', data.get('E')),
        data.get('lastUpdateId'),
    )


async def prints_for(req: m.GetRecentTrades, *, cash: bool) -> Row:
    data = await public('trades', cash=cash, symbol=req.symbol, limit=recent_limit(req.limit, 1000))
    result = []
    for item in rows(data):
        maker = item.get('isBuyerMaker')
        if type(maker) is not bool:
            raise ValueError('Invalid maker side')
        result.append(
            prints.trade(
                req,
                item.get('symbol', req.symbol),
                item.get('id'),
                item.get('price'),
                item.get('qty'),
                'sell' if maker else 'buy',
                item.get('time'),
            )
        )
    return prints.report(req, result)


async def read(req: m.Symbol, spec: Instrument, *, cash: bool) -> Row:
    if isinstance(req, m.GetOrderBook):
        return await depth(req, cash=cash)
    if isinstance(req, m.GetRecentTrades):
        return await prints_for(req, cash=cash)
    if isinstance(req, m.GetCandles):
        if req.interval not in INTERVALS:
            raise ValueError('Unsupported candle interval')
        data = await public(
            'klines',
            cash=cash,
            symbol=req.symbol,
            limit=recent_limit(req.limit, 1500),
            interval=req.interval,
            **windows.inclusive(req, 'startTime', 'endTime'),
        )
        return candles.series(req, candles.arrays(data, quote_at=7)) | {'quoteUnit': spec.quote}
    if isinstance(req, m.GetTicker):
        item = match(await public('ticker/24hr', cash=cash, symbol=req.symbol), req.symbol)
        positive(item.get('lastPrice'))
        return {
            'instId': req.symbol,
            'last': item['lastPrice'],
            'ts': epoch_ms(item.get('closeTime')),
            **fields(item, 'bidPrice askPrice openPrice highPrice lowPrice volume quoteVolume'),
        }
    if cash:
        raise ValueError('Unexpected spot query')
    return await derivatives(req)


async def derivatives(req: m.Symbol) -> Row:
    if isinstance(req, (m.GetFundingRate, m.GetMarkPrice, m.GetIndexPrice)):
        value = match(await public('premiumIndex', cash=False, symbol=req.symbol), req.symbol)
        if isinstance(req, m.GetFundingRate):
            return funding.report(
                req,
                [
                    funding.entry(
                        value.get('lastFundingRate'),
                        value.get('nextFundingTime'),
                        'lastFundingRate',
                        kind='latest',
                    )
                ],
            )
        return reference_price(
            req,
            value.get('markPrice' if isinstance(req, m.GetMarkPrice) else 'indexPrice'),
            value.get('time'),
        )
    if isinstance(req, m.GetFundingRateHistory):
        entries = rows(
            await public(
                'fundingRate',
                cash=False,
                symbol=req.symbol,
                limit=recent_limit(req.limit, FUNDING_LIMIT),
                **windows.inclusive(req, 'startTime', 'endTime'),
            )
        )
        return funding.report(
            req,
            [
                funding.entry(
                    match(i, req.symbol).get('fundingRate'), i.get('fundingTime'), 'fundingRate'
                )
                for i in entries
            ],
            origin='oldest',
        )
    raise ValueError('Unexpected market query')
