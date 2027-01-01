"""Public linear perpetual contract data."""

import re
import time

from votli.core import models as m
from votli.core.errors import UnsupportedError
from votli.core.rest import Call, fields, one, row, rows, text
from votli.core.values import Row, epoch_ms, positive
from votli.exchanges.bitget.client import PREFIX, get, product_type
from votli.products.derivatives import models as dm
from votli.products.derivatives import ratios
from votli.products.market.book import snapshot
from votli.products.market.candles import Grid, arrays
from votli.products.market.funding import entry
from votli.products.market.interest import observation
from votli.products.market.prints import report, trade


def normalize(symbol: str, *, settle: str = 'USDT') -> str:
    suffix = 'PERP' if settle == 'USDC' else 'USDT'
    base = r'[A-Z0-9\u3400-\u4dbf\u4e00-\u9fff]' if settle == 'USDT' else '[A-Z0-9]'
    if not re.fullmatch(base + '{1,32}' + suffix, symbol):
        raise ValueError('Expected a native Bitget symbol for this settlement currency')
    return symbol


async def product(path: str, symbol: str) -> Row:
    data = await get(
        Call(PREFIX + 'market/' + path, {'productType': product_type(symbol), 'symbol': symbol})
    )
    item = one(rows(data))
    if item.get('symbol') != symbol:
        raise ValueError('Unexpected Bitget instrument')
    return item


async def instrument(symbol: str, *, settle: str = 'USDT') -> dm.Instrument:
    data = await product('contracts', symbol)
    return parse_instrument(data, settle=settle)


def parse_instrument(data: Row, *, settle: str = 'USDT') -> dm.Instrument:
    symbol = normalize(str(data.get('symbol')), settle=settle)
    coins = data.get('supportMarginCoins')
    if (
        data.get('symbolType') != 'perpetual'
        or data.get('symbolStatus') != 'normal'
        or data.get('baseCoin') != symbol[:-4]
        or data.get('quoteCoin') != settle
        or not isinstance(coins, list)
        or settle not in coins
        or data.get('offTime') not in ('-1', '', '0')
    ):
        raise UnsupportedError('Expected an active perpetual', capability='instrument')
    decimals = text(data.get('pricePlace'))
    if not re.fullmatch('[0-9]|1[0-8]', decimals):
        raise ValueError('Invalid price precision')
    step = positive(data.get('sizeMultiplier'))
    minimum = positive(data.get('minTradeNum'))
    return dm.Instrument(
        venue='bitget',
        quote=settle,
        settle=settle,
        product=settle.lower() + '_perpetual',
        symbol=symbol,
        base=symbol[:-4],
        quantity_unit=m.QuantityUnit.BASE,
        contract_size=None,
        price_tick=positive(data.get('priceEndStep')).scaleb(-int(decimals)),
        step=step,
        minimum=minimum,
        limit_max=positive(data.get('maxOrderQty')),
        market_step=step,
        market_min=minimum,
        market_max=positive(data.get('maxMarketOrderQty')),
        min_notional=positive(data.get('minTradeUSDT')),
    )


async def ticker(symbol: str) -> Row:
    data = await product('ticker', symbol)
    positive(data.get('lastPr'))
    positive(data.get('markPrice'))
    return fields(data, 'symbol markPrice indexPrice bidPr askPr fundingRate ts') | {
        'lastPrice': data['lastPr']
    }


async def instruments(*, settle: str = 'USDT') -> list[Row]:
    return rows(await get(Call(PREFIX + 'market/contracts', {'productType': settle + '-FUTURES'})))


async def reference(symbol: str, *, index: bool) -> tuple[object, object]:
    item = await product('ticker', symbol)
    return item.get('indexPrice' if index else 'markPrice'), item.get('ts')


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


SPOT_GRID = Grid(page_limit=200)
CONTRACT_GRID = Grid(page_limit=200, page_days=90)


async def candles(req: m.GetCandles, *, spot_interval: str | None = None) -> list[Row]:
    spot = spot_interval is not None
    prefix = '/api/v2/spot/' if spot else PREFIX
    params: Row = {
        'symbol': req.symbol,
        'granularity': spot_interval or INTERVALS[req.interval],
        'limit': req.limit,
    }
    if not spot:
        params['productType'] = product_type(req.symbol)
    path = 'market/candles'
    window = req.window()
    if window:
        start, end = window
        now = time.time_ns() // 1_000_000
        if start > now:
            return []
        if end <= now:
            path = 'market/history-candles'
            params['endTime'] = end
            if not spot:
                params['startTime'] = start
        else:
            # Historical data excludes the current bucket, even if it was requested.
            params.update(startTime=start, endTime=end - 1)
    data = arrays(await get(Call(prefix + path, params)))
    if len(data) > req.limit:
        raise ValueError('Bitget candle response exceeds requested page')
    if window and spot and path == 'market/history-candles':
        # Spot history accepts only an upper bound and a count.
        data = [item for item in data if epoch_ms(item['openTime']) >= window[0]]
    return data


async def funding(req: m.GetFundingRate | m.GetFundingRateHistory) -> list[Row]:
    symbol = req.symbol
    limit = req.limit if isinstance(req, m.GetFundingRateHistory) else None
    if limit is None:
        i = await product('current-fund-rate', symbol)
        return [entry(i.get('fundingRate'), i.get('nextUpdate'), 'fundingRate', kind='current')]
    data = rows(
        await get(
            Call(
                PREFIX + 'market/history-fund-rate',
                {
                    'symbol': symbol,
                    'productType': product_type(symbol),
                    'pageSize': limit,
                    'pageNo': 1,
                },
            )
        )
    )
    if any(i.get('symbol') != symbol for i in data):
        raise ValueError('Bitget funding contract mismatch')
    return [entry(i.get('fundingRate'), i.get('fundingTime'), 'fundingRate') for i in data]


async def book(req: m.GetOrderBook, *, spot: bool = False) -> Row:
    params: Row = {'symbol': req.symbol, 'limit': req.limit}
    if spot:
        call = Call('/api/v2/spot/market/orderbook', params | {'type': 'step0'})
    else:
        call = Call(
            PREFIX + 'market/merge-depth',
            params | {'productType': product_type(req.symbol), 'precision': 'scale0'},
        )
    data = row(await get(call))
    return snapshot(req, data.get('bids'), data.get('asks'), data.get('ts'))


async def trades(req: m.GetRecentTrades, *, spot: bool = False) -> Row:
    params: Row = {'symbol': req.symbol, 'limit': req.limit}
    call = (
        Call('/api/v2/spot/market/fills', params)
        if spot
        else Call(PREFIX + 'market/fills', params | {'productType': product_type(req.symbol)})
    )
    return report(
        req,
        [
            trade(
                req,
                i.get('symbol'),
                i.get('tradeId'),
                i.get('price'),
                i.get('size'),
                i.get('side'),
                i.get('ts'),
            )
            for i in rows(await get(call))
        ],
    )


async def interest(symbol: str) -> Row:
    data = row(
        await get(
            Call(
                PREFIX + 'market/open-interest',
                {'productType': product_type(symbol), 'symbol': symbol},
            )
        )
    )
    item = one(rows(data.get('openInterestList')))
    return observation(symbol, item.get('symbol'), item.get('size'), data.get('ts'))


async def long_short(spec: dm.Instrument, sample: str, period: str, limit: int) -> Row:
    key = 'Account' if sample == 'active-accounts' else 'Position'
    path = PREFIX + 'market/' + key.lower() + '-long-short'
    raw = await get(Call(path, {'symbol': spec.symbol, 'period': period}))
    items = rows(raw)
    data = []
    for item in items:
        if item.get('symbol', spec.symbol) != spec.symbol:
            raise ValueError('Wrong Bitget ratio market')
        data.append(
            ratios.point(item.get('ts'), item.get('longShort' + key + 'Ratio'))
            | ratios.shares(item.get('long' + key + 'Ratio'), item.get('short' + key + 'Ratio'))
        )
    result = ratios.report(spec, sample, period, data, source=path, cohort='active_traders')
    return result | {
        'data': sorted(data, key=lambda v: epoch_ms(v['timestamp']))[-limit:],
        'sourceCount': len(data),
    }
