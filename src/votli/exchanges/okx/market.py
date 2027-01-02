"""OKX public pricing endpoints."""

from typing import TYPE_CHECKING
from urllib.parse import urlencode

from votli.core import models as m
from votli.core.rest import fields, text
from votli.core.values import number, positive
from votli.exchanges.okx import client as api
from votli.exchanges.okx.order import instrument_type
from votli.products.derivatives import ratios
from votli.products.market.book import snapshot
from votli.products.market.candles import arrays
from votli.products.market.funding import entry
from votli.products.market.interest import observation
from votli.products.market.prints import report, trade


if TYPE_CHECKING:
    from votli.core.values import Row
    from votli.products.derivatives import models as dm


def index_id(symbol: str) -> str:
    name = symbol.rsplit('-', 1)[0]
    if instrument_type(symbol) == 'OPTION' or name.endswith(('-USD_UM', '-USD_UM_XPERP')):
        return symbol.partition('-')[0] + '-USD'
    return name


async def reference(symbol: str, *, index: bool) -> tuple[object, object]:
    name = index_id(symbol) if index else symbol
    if index:
        item = api.one(await api.get(api.INDEX, instId=name))
    else:
        item = api.one(await api.get(api.MARK, instType=instrument_type(symbol), instId=name))
        if item.get('instType') != instrument_type(symbol):
            raise ValueError('Unexpected OKX mark price instrument type')
    if item.get('instId') != name:
        raise ValueError('Unexpected OKX price instrument')
    return item.get('idxPx' if index else 'markPx'), item.get('ts')


INTERVALS = {
    '1m': '1m',
    '5m': '5m',
    '15m': '15m',
    '30m': '30m',
    '1h': '1H',
    '4h': '4H',
    '1d': '1Dutc',
    '1w': '1Wutc',
}


async def candles(req: m.GetCandles) -> list[Row]:
    symbol, interval, limit = req.symbol, req.interval, req.limit
    window = req.window()
    bounds = {'before': window[0] - 1, 'after': window[1]} if window else {}
    query = urlencode({'instId': symbol, 'bar': INTERVALS[interval], 'limit': limit, **bounds})
    path = 'history-candles' if window else 'candles'
    data = await api.transport(f'/api/v5/market/{path}?' + query, None)
    if api.code(data.get('code')) != '0':
        raise ValueError('OKX candle request failed')
    return arrays(data.get('data'), quote_at=7, confirm=True)


def current_funding(item: Row) -> Row:
    # fundingTime belongs to fundingRate. The wire's nextFundingTime is one period later.
    return entry(item.get('fundingRate'), item.get('fundingTime'), 'fundingRate', kind='current')


async def funding(req: m.GetFundingRate | m.GetFundingRateHistory) -> list[Row]:
    symbol = req.symbol
    if isinstance(req, m.GetFundingRate):
        item = api.one(await api.get(api.FUNDING, instId=symbol))
        data = [item]
    else:
        window = req.window()
        bounds = {'before': str(window[0] - 1), 'after': str(window[1])} if window else {}
        data = await api.get(
            api.FUNDING_HISTORY, None, instId=symbol, limit=str(req.limit), **bounds
        )
    if any(i.get('instId') != symbol or i.get('instType') != 'SWAP' for i in data):
        raise ValueError('Unexpected OKX funding contract')
    if isinstance(req, m.GetFundingRate):
        return [current_funding(item) for item in data]
    return [entry(i.get('realizedRate'), i.get('fundingTime'), 'realizedRate') for i in data]


async def book(req: m.GetOrderBook) -> Row:
    data = api.one(await api.get(api.BOOK, instId=req.symbol, sz=str(req.limit)))
    return snapshot(req, data.get('bids'), data.get('asks'), data.get('ts'), data.get('seqId'))


async def trades(req: m.GetRecentTrades) -> Row:
    data = await api.get(api.PUBLIC_TRADES, instId=req.symbol, limit=str(req.limit))
    return report(
        req,
        [
            trade(
                req,
                i.get('instId'),
                i.get('tradeId'),
                i.get('px'),
                i.get('sz'),
                i.get('side'),
                i.get('ts'),
            )
            for i in data
        ],
    )


async def interest(symbol: str) -> Row:
    item = api.one(
        await api.get(api.OPEN_INTEREST, instType=instrument_type(symbol), instId=symbol)
    )
    return open_interest(symbol, item)


def open_interest(symbol: str, item: Row) -> Row:
    if item.get('instType') != instrument_type(symbol):
        raise ValueError('Unexpected OKX open interest scope')
    return observation(
        symbol,
        item.get('instId'),
        item.get('oi'),
        item.get('ts'),
        baseAmount=item.get('oiCcy'),
        usdValue=item.get('oiUsd'),
    )


async def tiers(req: dm.GetPositionTiers, spec: dm.Instrument) -> Row:
    kind = instrument_type(spec.symbol)
    family = '-'.join(spec.symbol.split('-')[:2])
    items = await api.get(api.TIERS, instType=kind, instFamily=family, tdMode=text(req.margin_mode))
    if not items:
        raise ValueError('Missing OKX position tiers')
    result = []
    last = None
    for index, item in enumerate(items, 1):
        low, high = number(item.get('minSz')), positive(item.get('maxSz'))
        if (
            item.get('instFamily') != family
            or item.get('instId') not in ('', None)
            or item.get('instType', kind) != kind
            or item.get('tdMode', req.margin_mode) != req.margin_mode
            or item.get('tier') != str(index)
            or high < low
            or (last is not None and (low < last or high <= last))
        ):
            raise ValueError('Invalid OKX position tier')
        last = high
        tier = fields(item, 'tier minSz maxSz')
        if kind == 'OPTION':
            positive(item.get('optMgnFactor'))
            tier['optMgnFactor'] = item['optMgnFactor']
        else:
            for key in ('imr', 'mmr', 'maxLever'):
                positive(item.get(key))
                tier[key] = item[key]
        result.append(tier)
    return {
        'source': api.TIERS,
        'scope': 'instrument_family',
        'instFamily': family,
        'instType': kind,
        'marginMode': req.margin_mode,
        'tierUnit': 'contract',
        'data': result,
    }


RATIO_PATHS = {
    'accounts': 'long-short-account-ratio-contract',
    'top-accounts': 'long-short-account-ratio-contract-top-trader',
    'top-positions': 'long-short-position-ratio-contract-top-trader',
}
LONG_PERIODS = ('6H', '12H', '1D', '2D', '3D', '5D', '1W', '1M', '3M')
RATIO_PERIODS = (
    '5m',
    '15m',
    '30m',
    '1H',
    '2H',
    '4H',
    *LONG_PERIODS,
    *(v + 'utc' for v in LONG_PERIODS),
)


async def long_short(spec: dm.Instrument, sample: str, period: str, limit: int) -> Row:
    path = '/api/v5/rubik/stat/contracts/' + RATIO_PATHS[sample]
    query = urlencode({'instId': spec.symbol, 'period': period, 'limit': limit})
    response = await api.transport(path + '?' + query, None)
    items = response.get('data')
    if api.code(response.get('code')) != '0' or not isinstance(items, list) or len(items) > limit:
        raise ValueError('Invalid OKX long/short response')
    data = []
    for item in items:
        if not isinstance(item, list) or len(item) != 2:
            raise ValueError('Expected a timestamp and a long/short ratio')
        data.append(ratios.point(item[0], item[1]))
    return ratios.report(
        spec,
        sample,
        period,
        data,
        source=path,
        cohort='all_traders' if sample == 'accounts' else 'top_5_percent_by_open_position_value',
    )
