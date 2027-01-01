"""Native pair identifiers and exact Indexer market data for dYdX Chain."""

import re
from decimal import Decimal
from urllib.parse import quote

from pydantic import Field

from votli.core import models as m
from votli.core.rest import fields, recent_limit, row, rows, text
from votli.core.values import Row, positive
from votli.exchanges.dydx.indexer import amount, epoch, get, iso, uint
from votli.products.market import candles, prints
from votli.products.market.book import snapshot
from votli.products.market.catalog import catalog_snapshot
from votli.products.market.funding import report as funding_report


FUNDING_LIMIT = 1000
INTERVALS = {
    '1m': '1MIN',
    '5m': '5MINS',
    '15m': '15MINS',
    '30m': '30MINS',
    '1h': '1HOUR',
    '4h': '4HOURS',
    '1d': '1DAY',
}


class GetFundingRate(m.Symbol):
    """Next funding rate from the Indexer. This is an indicative rate."""


class Instrument(m.Pair):
    venue: str = 'dydx'
    product: str = 'usdc_perpetual'
    quote: str = 'USD'
    settle: str = 'USDC'
    quantity_unit: str = 'base'
    clob_pair_id: int
    trading_status: str
    margin_type: str
    step: Decimal
    price_tick: Decimal
    atomic_resolution: int = Field(ge=-36, le=18)
    quantum_conversion_exponent: int = Field(ge=-36, le=18)
    step_base_quantums: int = Field(gt=0)
    subticks_per_tick: int = Field(gt=0)

    @property
    def price_exponent(self) -> int:
        return self.atomic_resolution - self.quantum_conversion_exponent + 6


def symbol(value: object) -> str:
    name = text(value)
    if not re.fullmatch(r'[A-Za-z0-9_.,-]{1,160}-USD', name):
        raise ValueError('Expected a dYdX native ticker')
    return name


async def markets(ticker: str | None = None) -> Row:
    params: Row = {'ticker': symbol(ticker)} if ticker is not None else {}
    data = row(await get('perpetualMarkets', params))
    return row(data.get('markets'))


def parse(ticker: str, item: Row) -> Instrument:
    if symbol(item.get('ticker')) != ticker:
        raise ValueError('Inconsistent ticker')
    spec = Instrument(
        symbol=ticker,
        base=ticker.removesuffix('-USD'),
        clob_pair_id=uint(item.get('clobPairId')),
        trading_status=text(item.get('status')),
        margin_type=text(item.get('marketType')),
        step=positive(item.get('stepSize')),
        price_tick=positive(item.get('tickSize')),
        atomic_resolution=scale(item.get('atomicResolution')),
        quantum_conversion_exponent=scale(item.get('quantumConversionExponent')),
        step_base_quantums=uint(item.get('stepBaseQuantums'), 64),
        subticks_per_tick=uint(item.get('subticksPerTick')),
    )
    if (
        spec.step.scaleb(-spec.atomic_resolution) != spec.step_base_quantums
        or spec.price_tick.scaleb(spec.price_exponent) != spec.subticks_per_tick
    ):
        raise ValueError('Inconsistent market tick or quantum scale')
    return spec


def scale(value: object) -> int:
    if type(value) is not int:
        raise ValueError('Expected an integer scale')
    return value


async def instrument(ticker: str) -> tuple[Instrument, Row]:
    data = await markets(ticker)
    item = row(data.get(ticker))
    return parse(ticker, item), item


async def catalog(req: m.GetInstruments) -> Row:
    result = []
    ids = set()
    source = await markets()
    for key, val in source.items():
        item = row(val)
        if item.get('status') not in ('ACTIVE', 'POST_ONLY'):
            continue
        spec = parse(key, item)
        if spec.clob_pair_id in ids:
            raise ValueError('Duplicate dYdX pair ID')
        ids.add(spec.clob_pair_id)
        if req.base and spec.base.casefold() != req.base.casefold():
            continue
        if req.search and req.search.casefold() not in key.casefold():
            continue
        result.append(spec.model_dump(mode='json'))
    return catalog_snapshot(result, len(ids), unavailable=len(source) - len(ids))


async def depth(req: m.GetOrderBook) -> Row:
    recent_limit(req.limit, 100)
    raw = row(await get('orderbooks/perpetualMarket/' + quote(req.symbol, safe='')))
    sides = []
    for key in ('bids', 'asks'):
        data = rows(raw.get(key))
        sides.append([[level.get('price'), level.get('size')] for level in data[: req.limit]])
    return snapshot(req, sides[0], sides[1], None)


async def funding(req: m.GetFundingRateHistory) -> Row:
    window = req.window()
    bounds = {'effectiveBeforeOrAt': iso(window[1] - 1)} if window else {}
    raw = row(
        await get(
            'historicalFunding/' + quote(req.symbol, safe=''),
            {'limit': recent_limit(req.limit, FUNDING_LIMIT), **bounds},
        )
    )
    native = rows(raw.get('historicalFunding'))
    if len(native) > req.limit:
        raise ValueError('Excess funding rows')
    data: list[Row] = []
    previous = None
    for item in native:
        if item.get('ticker') != req.symbol:
            raise ValueError('Unexpected funding symbol')
        stamp = epoch(item.get('effectiveAt'))
        if window:
            if stamp >= window[1] or (previous is not None and stamp >= previous):
                raise ValueError('Unexpected Indexer settlement time or order')
            previous = stamp
            if stamp < window[0]:
                continue
        data.append(
            {
                'rate': amount(item.get('rate'), signed=True),
                'fundingTime': stamp,
                'kind': 'settled',
            }
        )
    return funding_report(req, data, origin='newest')


async def history(req: m.GetCandles) -> Row:
    if req.interval not in INTERVALS:
        raise ValueError('Unknown candle resolution')
    resolution = INTERVALS[req.interval]
    window = req.window()
    bounds = {'fromISO': iso(window[0]), 'toISO': iso(window[1] - 1)} if window else {}
    raw = row(
        await get(
            'candles/perpetualMarkets/' + quote(req.symbol, safe=''),
            {'resolution': resolution, 'limit': recent_limit(req.limit, 1000), **bounds},
        )
    )
    result = []
    for entry in rows(raw.get('candles')):
        if entry.get('ticker') != req.symbol or entry.get('resolution') != resolution:
            raise ValueError('Inconsistent dYdX candle')
        result.append(
            candles.candle(
                [
                    epoch(entry.get('startedAt')),
                    *(
                        entry.get(k)
                        for k in ('open', 'high', 'low', 'close', 'baseTokenVolume', 'usdVolume')
                    ),
                ]
            )
        )
    return candles.series(req, result) | {'quoteUnit': 'USD'}


async def trades(req: m.GetRecentTrades) -> Row:
    raw = row(
        await get(
            'trades/perpetualMarket/' + quote(req.symbol, safe=''),
            {'limit': recent_limit(req.limit, 1000)},
        )
    )
    return prints.report(
        req,
        [
            prints.trade(
                req,
                v.get('ticker', req.symbol),
                v.get('id'),
                v.get('price'),
                v.get('size'),
                v.get('side'),
                epoch(v.get('createdAt')),
            )
            for v in rows(raw.get('trades'))
        ],
    )


async def read(req: m.Symbol) -> Row:
    spec, data = await instrument(req.symbol)
    if isinstance(req, m.GetInstrument):
        return spec.model_dump(mode='json')
    if isinstance(req, m.GetOrderBook):
        return await depth(req)
    if isinstance(req, m.GetRecentTrades):
        return await trades(req)
    if isinstance(req, m.GetCandles):
        return await history(req)
    if isinstance(req, m.GetFundingRateHistory):
        return await funding(req)
    return latest(req, data)


def latest(req: m.Symbol, data: Row) -> Row:
    result: Row = {'instId': req.symbol}
    if isinstance(req, GetFundingRate):
        return result | {
            'data': [
                {
                    'rate': amount(data.get('nextFundingRate'), signed=True),
                    'kind': 'indicative',
                    'sourceField': 'nextFundingRate',
                }
            ]
        }
    if isinstance(req, m.GetOpenInterest):
        return result | {'openInterest': amount(data.get('openInterest'))}
    if isinstance(req, m.GetTicker):
        positive(data.get('oraclePrice'))
        return result | fields(data, 'oraclePrice volume24H trades24H priceChange24H')
    raise ValueError('Unexpected dYdX read')
