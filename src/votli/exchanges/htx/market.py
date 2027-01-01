"""Separate market routes for HTX spot, linear futures and native indexes."""

import re

from votli.core import models as m
from votli.core.rest import decimal_string, one, row, rows, text
from votli.core.values import Row, epoch_ms, number, positive
from votli.exchanges.htx.client import DELIVERY, SWAP, public
from votli.products.derivatives import models as dm
from votli.products.derivatives import ratios
from votli.products.market.book import snapshot
from votli.products.market.candles import candle
from votli.products.market.catalog import CatalogExclusionError
from votli.products.market.expiry import calendar, expiry
from votli.products.market.funding import entry
from votli.products.market.interest import observation
from votli.products.market.prints import report, trade
from votli.products.spot.models import precision


RATIO_PERIODS = ('5min', '15min', '30min', '60min', '4hour', '1day')
CONTRACT = '/linear-swap-api/v1/swap_contract_info'
MARKET = '/linear-swap-ex/market/'
INTERVALS = {
    '1m': '1min',
    '5m': '5min',
    '15m': '15min',
    '30m': '30min',
    '1h': '60min',
    '4h': '4hour',
    '1d': '1day',
    '1w': '1week',
    '1M': '1mon',
}


def normalize(symbol: str) -> str:
    if not re.fullmatch(r'[A-Z0-9\u3400-\u4dbf\u4e00-\u9fff]{1,32}-USDT', symbol):
        raise CatalogExclusionError('symbol', 'Expected an HTX USDT perpetual')
    return symbol


DELIVERY_TYPES = ('this_week', 'next_week', 'quarter', 'next_quarter')


def delivery_symbol(symbol: str) -> str:
    if not re.fullmatch('[A-Z0-9]{1,32}-USDT-[0-9]{6}', symbol):
        raise ValueError('Expected an HTX linear delivery contract')
    calendar(symbol[-6:])
    return symbol


def delivery_terms(item: Row, symbol: str) -> int:
    if (
        item.get('contract_type') not in DELIVERY_TYPES
        or item.get('delivery_date') != '20' + symbol[-6:]
    ):
        raise ValueError('HTX delivery date mismatch')
    return expiry(item.get('delivery_time'), symbol[-6:])


def parse(item: Row, *, dated: bool = False) -> dm.Instrument:
    symbol = (delivery_symbol if dated else normalize)(text(item.get('contract_code')))
    base = text(item.get('symbol'))
    if (
        (symbol.rsplit('-', 1)[0] if dated else symbol) != base + '-USDT'
        or item.get('trade_partition') != 'USDT'
        or item.get('business_type') != ('futures' if dated else 'swap')
        or item.get('contract_status') != 1
        or (
            dated
            and (item.get('support_margin_mode') != 'cross' or item.get('pair') != base + '-USDT')
        )
        or (not dated and (item.get('contract_type') != 'swap' or item.get('delivery_time')))
    ):
        raise CatalogExclusionError('unavailable', 'Not an eligible HTX linear contract')
    minimum = positive(decimal_string(item.get('min_order_volume')))
    step = precision(item.get('volume_precision'))
    return dm.Instrument(
        venue='htx',
        symbol=symbol,
        product='usdt_futures' if dated else 'usdt_perpetual',
        trading_status='1' if dated else None,
        expires_at=delivery_terms(item, symbol) if dated else None,
        base=base,
        quantity_unit=m.QuantityUnit.CONTRACT,
        contract_size=positive(decimal_string(item.get('contract_size'))),
        price_tick=positive(decimal_string(item.get('price_tick'))),
        minimum=minimum,
        step=step,
        limit_max=None,
        market_min=minimum,
        market_step=step,
        market_max=None,
    )


async def instruments(*, dated: bool = False) -> list[Row]:
    return rows((await public(CONTRACT, business_type='futures' if dated else 'swap')).get('data'))


async def instrument(symbol: str, *, dated: bool = False) -> dm.Instrument:
    if dated:
        delivery_symbol(symbol)
        raw = await public(CONTRACT, business_type='futures', contract_code=symbol)
    else:
        raw = await public(CONTRACT, contract_code=symbol)
    spec = parse(one(rows(raw.get('data'))), dated=dated)
    if spec.symbol != symbol:
        raise ValueError('HTX instrument mismatch')
    return spec


async def quotes(path: str, symbol: str, *, spot: bool = False, **params: object) -> Row:
    if spot:
        return await public('/market/' + path, spot=True, symbol=symbol.lower(), **params)
    if '-' not in symbol:
        return await public('/market/' + path, spot=False, symbol=symbol, **params)
    prefix = '/swap-ex/market/' if symbol.endswith('-USD') else MARKET
    return await public(prefix + path, spot=False, contract_code=symbol, **params)


async def reference(symbol: str, *, index: bool) -> tuple[object, object]:
    if '-' not in symbol:
        if index:
            base = symbol[:-6]
            item = one(rows((await public('/api/v1/contract_index', symbol=base)).get('data')))
            if item.get('symbol') != base:
                raise ValueError('Wrong HTX delivery index')
            return decimal_string(item.get('index_price')), item.get('index_ts')
        reply = await public(
            '/index/market/history/mark_price_kline', symbol=symbol, period='1min', size=1
        )
        bar = one(rows(reply.get('data')))
        return decimal_string(bar.get('close')), str(bar.get('id')) + '000'
    coin = symbol.endswith('-USD')
    if index:
        if '-USDT-' in symbol:
            symbol = symbol.rsplit('-', 1)[0]
        route = '/swap-api/v1/swap_index' if coin else '/linear-swap-api/v1/swap_index'
        item = one(rows((await public(route, contract_code=symbol)).get('data')))
        if item.get('contract_code') != symbol:
            raise ValueError('Index symbol mismatch')
        return decimal_string(item.get('index_price')), item.get('index_ts')
    raw = await public(
        '/index/market/history/swap_mark_price_kline'
        if coin
        else '/index/market/history/linear_swap_mark_price_kline',
        contract_code=symbol,
        period='1min',
        size=1,
    )
    bar = one(rows(raw.get('data')))
    return decimal_string(bar.get('close')), str(bar.get('id')) + '000'


async def ticker(symbol: str, *, spot: bool = False) -> Row:
    reply = await quotes('detail/merged', symbol, spot=spot)
    tick = row(reply.get('tick'))
    data: Row = {
        'lastPrice': decimal_string(tick.get('close')),
        'timestamp': epoch_ms(tick.get('ts', reply.get('ts'))),
    }
    if not spot:
        mark, stamp = await reference(symbol, index=False)
        data.update(markPrice=mark, markBarStart=epoch_ms(stamp), markSource='1min_close')
    return data


async def interest(symbol: str) -> Row:
    raw = await public('/v5/market/open_interest', contract_code=symbol)
    data = row(raw.get('data'))
    return observation(
        symbol,
        data.get('contract_code'),
        data.get('volume'),
        raw.get('ts'),
        baseAmount=data.get('amount'),
        quoteValue=data.get('value'),
    )


async def funding(req: m.GetFundingRate | m.GetFundingRateHistory) -> list[Row]:
    symbol = req.symbol
    path = '/v5/market/funding_rate'
    params: Row = {'contract_code': symbol}
    if isinstance(req, m.GetFundingRateHistory):
        path += '_history'
        params['limit'] = req.limit
        if window := req.window():
            # HTX accepts milliseconds but truncates the lower filter to whole seconds.
            start = (window[0] + 999) // 1000 * 1000
            if start >= window[1]:
                return []
            params.update(start_time=start, end_time=window[1] - 1)
    reply = await public(path, spot=False, **params)
    items = rows(reply.get('data'))
    if any(i.get('contract_code') != symbol for i in items):
        raise ValueError('Funding symbol mismatch')
    return [
        entry(
            i.get('funding_rate'),
            i.get('funding_time'),
            'funding_rate',
            kind='latest' if isinstance(req, m.GetFundingRate) else 'settled',
        )
        for i in items
    ]


async def candles(req: m.GetCandles, *, spot: bool = False) -> list[Row]:
    symbol, interval, limit = req.symbol, req.interval, req.limit
    window = req.window()
    params = (
        {'from': window[0] // 1000, 'to': (window[1] - 1) // 1000} if window else {'size': limit}
    )
    raw = await quotes('history/kline', symbol, spot=spot, period=INTERVALS[interval], **params)
    keys = (
        'open',
        'high',
        'low',
        'close',
        'amount' if spot else 'vol',
        'vol' if spot else 'trade_turnover',
    )
    if not spot and (symbol.endswith('-USD') or '-' not in symbol):
        return [
            candle(
                [str(i.get('id')) + '000', *[decimal_string(i.get(k)) for k in keys[:5]]],
                quote_at=None,
            )
            for i in rows(raw.get('data'))
        ]
    return [
        candle([str(i.get('id')) + '000', *[decimal_string(i.get(k)) for k in keys]])
        for i in rows(raw.get('data'))
    ]


async def book(req: m.GetOrderBook, *, spot: bool = False) -> Row:
    reply = await quotes('depth', req.symbol, spot=spot, type='step0')
    tick = row(reply.get('tick'))
    bids, asks = tick.get('bids'), tick.get('asks')
    if type(bids) is not list or type(asks) is not list:
        raise ValueError('Missing HTX depth')
    return snapshot(req, bids[: req.limit], asks[: req.limit], tick.get('ts'), tick.get('version'))


async def trades(req: m.GetRecentTrades, *, spot: bool = False) -> Row:
    data = await quotes('history/trade', req.symbol, spot=spot, size=req.limit)
    items = [i for batch in rows(data.get('data')) for i in rows(batch.get('data'))]
    items.sort(key=lambda i: epoch_ms(i.get('ts')), reverse=True)
    return report(
        req,
        [
            trade(
                req,
                req.symbol,
                i.get('trade-id' if spot else 'id'),
                i.get('price'),
                i.get('amount'),
                i.get('direction'),
                i.get('ts'),
            )
            for i in items[: req.limit]
        ],
    )


def ratio_point(item: Row, *, accounts: bool) -> Row:
    result = ratios.shares(item.get('buy_ratio'), item.get('sell_ratio'))
    if accounts:
        locked = decimal_string(item.get('locked_ratio'))
        if number(locked) > 1:
            raise ValueError('Invalid locked share')
        result['lockedShare'] = locked
    return result | {'timestamp': epoch_ms(item.get('ts'))}


async def long_short(spec: dm.Instrument, sample: str, period: str, limit: int) -> Row:
    dated = spec.product.endswith('_futures')
    code = spec.symbol
    if spec.inverse:
        prefix = DELIVERY if dated else SWAP
        if dated:
            code = spec.base
    else:
        prefix = '/linear-swap-api/v1/swap_'
        if dated:
            code = spec.base + '-USDT-FUTURES'
    accounts = sample == 'top-accounts'
    path = prefix + ('elite_account_ratio' if accounts else 'elite_position_ratio')
    key = 'symbol' if spec.inverse and dated else 'contract_code'
    response = await public(path, spot=False, period=period, **{key: code})
    info = row(response.get('data'))
    if info.get('symbol') != spec.base or info.get(key) != code:
        raise ValueError('Wrong HTX market for sentiment')
    if not spec.inverse and (
        info.get('business_type') != ('futures' if dated else 'swap')
        or info.get('pair') != spec.base + '-USDT'
        or info.get('trade_partition', 'USDT') != 'USDT'
    ):
        raise ValueError('Wrong HTX linear family')
    items = [ratio_point(item, accounts=accounts) for item in rows(info.get('list'))]
    return ratios.report(
        spec,
        sample,
        period,
        items,
        source=path,
        scope='delivery_family' if dated else 'symbol',
        cohort='venue_top_traders',
        shares_only=True,
        latest=limit,
    ) | {'seriesId': code}
