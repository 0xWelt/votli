"""Direct USDT futures. Quantity is in contracts, including decimal contracts."""

import re
from decimal import Decimal
from urllib.parse import quote as quote_path

from votli.core import models as m
from votli.core.errors import UnsupportedError
from votli.core.rest import Call, decimal_string, fields, one, row, rows, text
from votli.core.values import Row, number, positive
from votli.exchanges.gate.client import BTC_PREFIX, DELIVERY, PREFIX, get, prefix
from votli.products.derivatives import models as dm
from votli.products.derivatives import ratios
from votli.products.market.book import snapshot
from votli.products.market.candles import candle
from votli.products.market.catalog import CatalogExclusionError
from votli.products.market.expiry import calendar, expiry
from votli.products.market.funding import entry
from votli.products.market.interest import observation
from votli.products.market.prints import report, trade


def inverse_symbol(symbol: str) -> str:
    if symbol != 'BTC_USD':
        raise ValueError('Expected Gate BTC_USD')
    return symbol


def normalize(symbol: str) -> str:
    if not re.fullmatch(r'[A-Z0-9\u3400-\u4dbf\u4e00-\u9fff]{1,32}_USDT', symbol):
        raise CatalogExclusionError('symbol', 'Expected a native Gate USDT perpetual contract')
    return symbol


def delivery_symbol(symbol: str) -> str:
    if not re.fullmatch('[A-Z0-9]{1,32}_USDT_20[0-9]{6}', symbol):
        raise ValueError('Expected a dated Gate USDT contract')
    calendar(symbol[-6:])
    return symbol


def delivery_spec(data: Row) -> dm.Instrument:
    symbol = delivery_symbol(text(data.get('name')))
    pair = symbol.rsplit('_', 1)[0]
    if (
        data.get('underlying') != pair
        or data.get('type') != 'direct'
        or data.get('in_delisting') is not False
    ):
        raise CatalogExclusionError('unavailable', 'Unavailable Gate delivery contract')
    deadline = expiry(str(data.get('expire_time')) + '000', symbol[-6:])
    minimum = positive(decimal_string(data.get('order_size_min')))
    maximum = positive(decimal_string(data.get('order_size_max')))
    if minimum % 1 or maximum % 1 or maximum < minimum:
        raise ValueError('Invalid Gate order size limits')
    return dm.Instrument(
        venue='gate',
        product='usdt_futures',
        symbol=symbol,
        base=pair[:-5],
        expires_at=deadline,
        trading_status='not_delisting',
        quantity_unit=m.QuantityUnit.CONTRACT,
        contract_size=positive(data.get('quanto_multiplier')),
        price_tick=positive(data.get('order_price_round')),
        step=Decimal(1),
        minimum=minimum,
        limit_max=maximum,
        market_min=minimum,
        market_step=Decimal(1),
        market_max=maximum,
    )


async def instrument(symbol: str) -> dm.Instrument:
    data = row(await get(Call(prefix(symbol) + 'contracts/' + quote_path(symbol, safe=''))))
    if data.get('name') != symbol:
        raise ValueError('Gate instrument mismatch')
    if prefix(symbol) == DELIVERY:
        return delivery_spec(data)
    return parse_instrument(data, inverse=symbol == 'BTC_USD')


def parse_instrument(data: Row, *, inverse: bool = False) -> dm.Instrument:
    symbol = (inverse_symbol if inverse else normalize)(str(data.get('name')))
    if (
        data.get('name') != symbol
        or data.get('type') != ('inverse' if inverse else 'direct')
        or data.get('status') != 'trading'
        or data.get('in_delisting') is not False
    ):
        raise UnsupportedError('Expected a trading Gate perpetual', capability='instrument')
    minimum = positive(data.get('order_size_min'))
    fractional = data.get('enable_decimal')
    if type(fractional) is not bool or (not fractional and minimum % 1):
        raise ValueError('Inconsistent decimal contract rules')
    maximum = positive(data.get('order_size_max'))
    market_max = number(data.get('market_order_size_max', '0')) or maximum
    return dm.Instrument(
        venue='gate',
        symbol=symbol,
        base='BTC' if inverse else symbol[:-5],
        settle='BTC' if inverse else 'USDT',
        quote='USD' if inverse else 'USDT',
        product='coin_perpetual' if inverse else 'usdt_perpetual',
        inverse=inverse,
        contract_value_currency='USD' if inverse else None,
        quantity_unit=m.QuantityUnit.CONTRACT,
        contract_size=Decimal(1) if inverse else positive(data.get('quanto_multiplier')),
        price_tick=positive(data.get('order_price_round')),
        step=minimum,
        minimum=minimum,
        limit_max=maximum,
        market_step=minimum,
        market_min=minimum,
        market_max=market_max,
    )


async def quote(symbol: str) -> Row:
    data = one(rows(await get(Call(prefix(symbol) + 'tickers', {'contract': symbol}))))
    if data.get('contract') != symbol:
        raise ValueError('Gate ticker mismatch')
    return data


async def ticker(symbol: str) -> Row:
    data = await quote(symbol)
    positive(data.get('last'))
    positive(data.get('mark_price'))
    return fields(data, 'contract index_price funding_rate highest_bid lowest_ask cur_time') | {
        'lastPrice': data['last'],
        'markPrice': data['mark_price'],
    }


async def instruments(*, inverse: bool = False, delivery: bool = False) -> list[Row]:
    if delivery:
        return rows(await get(Call(DELIVERY + 'contracts')))
    return rows(await get(Call((BTC_PREFIX if inverse else PREFIX) + 'contracts')))


async def reference(symbol: str, *, index: bool) -> tuple[object, object]:
    item = await quote(symbol)
    return item.get('index_price' if index else 'mark_price'), item.get('cur_time')


INTERVALS = {v: v for v in ('1m', '5m', '15m', '30m', '1h', '4h', '8h', '1d', '1w')}


def candle_range(req: m.GetCandles) -> Row:
    # Gate rejects limit in conjunction with native time bounds.
    if window := req.window():
        return {'from': window[0] // 1000, 'to': (window[1] - 1) // 1000}
    return {'limit': req.limit}


async def candles(req: m.GetCandles) -> list[Row]:
    symbol, interval = req.symbol, req.interval
    items = rows(
        await get(
            Call(
                prefix(symbol) + 'candlesticks',
                {
                    'contract': symbol,
                    'interval': INTERVALS[interval],
                    **candle_range(req),
                    'timezone': 'utc0',
                },
            )
        )
    )
    if prefix(symbol) == DELIVERY:
        return [
            candle(
                [
                    str(i.get('t')) + '000',
                    i.get('o'),
                    i.get('h'),
                    i.get('l'),
                    i.get('c'),
                    decimal_string(i.get('v')),
                ],
                quote_at=None,
            )
            for i in items
        ]
    return [
        candle(
            [
                str(i.get('t')) + '000',
                i.get('o'),
                i.get('h'),
                i.get('l'),
                i.get('c'),
                i.get('v'),
                i.get('sum'),
            ]
        )
        for i in items
    ]


async def funding(req: m.GetFundingRate | m.GetFundingRateHistory) -> list[Row]:
    symbol = req.symbol
    if isinstance(req, m.GetFundingRate):
        i = row(await get(Call(prefix(symbol) + 'contracts/' + quote_path(symbol, safe=''))))
        if i.get('name') != symbol:
            raise ValueError('Gate funding contract mismatch')
        return [
            entry(
                i.get('funding_rate'),
                str(i.get('funding_next_apply')) + '000',
                'funding_rate',
                kind='current',
            )
        ]
    params: Row = {'contract': symbol, 'limit': req.limit}
    if window := req.window():
        start, end = ((t + 999) // 1000 for t in window)
        if start >= end:
            return []
        params.update({'from': start, 'to': end})
    data = rows(await get(Call(prefix(symbol) + 'funding_rate', params)))
    return [entry(i.get('r'), str(i.get('t')) + '000', 'r') for i in data]


async def book(req: m.GetOrderBook) -> Row:
    data = row(
        await get(
            Call(
                prefix(req.symbol) + 'order_book',
                {'contract': req.symbol, 'limit': req.limit, 'with_id': 'true'},
            )
        )
    )

    def side(name: str) -> list[list[object]]:
        return [[i.get('p'), i.get('s')] for i in rows(data.get(name))]

    update = number(str(data.get('update')))
    return snapshot(req, side('bids'), side('asks'), int(update * 1000), data.get('id'))


async def trades(req: m.GetRecentTrades) -> Row:
    data = rows(
        await get(Call(prefix(req.symbol) + 'trades', {'contract': req.symbol, 'limit': req.limit}))
    )
    result = []
    for i in data:
        size = str(i.get('size'))
        side = 'sell' if size.startswith('-') else 'buy'
        # Futures create_time is in seconds, even on responses whose create_time_ms mirrors it.
        timestamp = int(number(str(i.get('create_time'))) * 1000)
        result.append(
            trade(
                req,
                i.get('contract'),
                i.get('id'),
                i.get('price'),
                size.removeprefix('-'),
                side,
                timestamp,
            )
        )
    return report(req, result)


async def stats(symbol: str, period: str, limit: int) -> list[Row]:
    query: Row = {'contract': symbol, 'interval': period, 'limit': limit}
    items = rows(await get(Call(prefix(symbol) + 'contract_stats', query)))
    if len(items) > limit or any(v.get('contract', symbol) != symbol for v in items):
        raise ValueError('Mismatched Gate contract statistics')
    return items


RATIO_FIELDS = {
    'accounts': 'lsr_account',
    'top-accounts': 'top_lsr_account',
    'top-positions': 'top_lsr_size',
}


async def long_short(spec: dm.Instrument, sample: str, period: str, limit: int) -> Row:
    items = await stats(spec.symbol, period, limit)
    data = [ratios.point(str(v.get('time')) + '000', v.get(RATIO_FIELDS[sample])) for v in items]
    return ratios.report(
        spec,
        sample,
        period,
        data,
        source=prefix(spec.symbol) + 'contract_stats',
        cohort='position_holders' if sample == 'accounts' else 'venue_top_traders',
    )


async def interest(symbol: str) -> Row:
    if prefix(symbol) == DELIVERY:
        product = row(await get(Call(DELIVERY + 'contracts/' + quote_path(symbol, safe=''))))
        delivery_spec(product)
        return observation(
            symbol, product.get('name'), product.get('position_size'), None, scope='long_positions'
        )
    item = one(await stats(symbol, '5m', 1))
    return interest_sample(symbol, item)


def interest_sample(symbol: str, item: Row) -> Row:
    return observation(
        symbol,
        item.get('contract', symbol),
        item.get('open_interest'),
        str(item.get('time')) + '000',
        interval='5m',
        quoteValue=item.get('open_interest_usd'),
    )


async def tiers(req: dm.GetPositionTiers, spec: dm.Instrument) -> Row:
    path = prefix(spec.symbol) + 'risk_limit_tiers'
    items = rows(await get(Call(path, {'contract': req.symbol})))
    if not items:
        raise ValueError('Missing Gate risk tiers')
    previous = Decimal(0)
    result: list[Row] = []
    for index, item in enumerate(items, 1):
        ceiling = positive(item.get('risk_limit'))
        if (
            item.get('contract', spec.symbol) != spec.symbol
            or type(item.get('tier')) is not int
            or item['tier'] != index
            or ceiling <= previous
        ):
            raise ValueError('Unexpected Gate tier')
        previous = ceiling
        for name in ('initial_rate', 'maintenance_rate', 'leverage_max'):
            positive(item.get(name))
        if item.get('deduction') is not None:
            number(item['deduction'])
        result.append(
            fields(item, 'tier risk_limit initial_rate maintenance_rate leverage_max deduction')
        )
    return {'source': path, 'scope': 'symbol', 'tierUnit': spec.settle, 'data': result}
