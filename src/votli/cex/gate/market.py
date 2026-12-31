"""Direct USDT futures. Quantity is in contracts, including decimal contracts."""

import re
from decimal import Decimal

from votli import models as m
from votli.cex.book import snapshot
from votli.cex.candles import candle
from votli.cex.common import Row, number, positive
from votli.cex.funding import entry
from votli.cex.gate.client import BTC_PREFIX, PREFIX, get, prefix
from votli.cex.interest import observation
from votli.cex.prints import report, trade
from votli.cex.rest import Call, fields, one, row, rows
from votli.cex.runtime import UnsupportedError


def inverse_symbol(symbol: str) -> str:
    if symbol != 'BTC_USD':
        raise ValueError('Expected Gate BTC_USD')
    return symbol


def normalize(symbol: str) -> str:
    if not re.fullmatch('[A-Z0-9]{1,32}_USDT', symbol):
        raise ValueError('Expected a native Gate USDT perpetual contract')
    return symbol


async def instrument(symbol: str) -> m.Instrument:
    data = row(await get(Call(prefix(symbol) + 'contracts/' + symbol)))
    if data.get('name') != symbol:
        raise ValueError('Gate instrument mismatch')
    return parse_instrument(data, inverse=symbol == 'BTC_USD')


def parse_instrument(data: Row, *, inverse: bool = False) -> m.Instrument:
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
    return m.Instrument(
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


async def instruments(*, inverse: bool = False) -> list[Row]:
    return rows(await get(Call((BTC_PREFIX if inverse else PREFIX) + 'contracts')))


async def reference(symbol: str, *, index: bool) -> tuple[object, object]:
    item = await quote(symbol)
    return item.get('index_price' if index else 'mark_price'), item.get('cur_time')


INTERVALS = {v: v for v in ('1m', '5m', '15m', '30m', '1h', '4h', '8h', '1d', '1w')}


async def candles(symbol: str, interval: str, limit: int) -> list[Row]:
    items = rows(
        await get(
            Call(
                prefix(symbol) + 'candlesticks',
                {
                    'contract': symbol,
                    'interval': INTERVALS[interval],
                    'limit': limit,
                    'timezone': 'utc0',
                },
            )
        )
    )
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


async def funding(symbol: str, limit: int | None) -> list[Row]:
    if limit is None:
        i = row(await get(Call(prefix(symbol) + 'contracts/' + symbol)))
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
    data = rows(
        await get(Call(prefix(symbol) + 'funding_rate', {'contract': symbol, 'limit': limit}))
    )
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


async def interest(symbol: str) -> Row:
    item = one(
        rows(
            await get(
                Call(
                    prefix(symbol) + 'contract_stats',
                    {'contract': symbol, 'interval': '5m', 'limit': 1},
                )
            )
        )
    )
    return observation(
        symbol,
        item.get('contract', symbol),
        item.get('open_interest'),
        str(item.get('time')) + '000',
        interval='5m',
        quoteValue=item.get('open_interest_usd'),
    )
