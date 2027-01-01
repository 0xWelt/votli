"""Native contract specifications and anonymous MEXC order book data."""

import re
from typing import TYPE_CHECKING

from votli.core import models as m
from votli.core.rest import decimal_string, row, rows, text
from votli.core.values import Row, epoch_ms, positive
from votli.exchanges.mexc.client import CONTRACT, SPOT, public
from votli.products.derivatives import models as dm
from votli.products.market.book import snapshot
from votli.products.market.candles import base_turnover, candle
from votli.products.market.catalog import CatalogExclusionError
from votli.products.market.funding import entry
from votli.products.market.interest import observation
from votli.products.market.prints import report, trade


if TYPE_CHECKING:
    from decimal import Decimal

INTERVALS = {
    '1m': 'Min1',
    '5m': 'Min5',
    '15m': 'Min15',
    '30m': 'Min30',
    '1h': 'Min60',
    '4h': 'Hour4',
    '8h': 'Hour8',
    '1d': 'Day1',
    '1w': 'Week1',
    '1M': 'Month1',
}


def normalize(symbol: str, *, quote_currency: str = 'USDT') -> str:
    if not re.fullmatch(r'[A-Z0-9]{1,32}_' + re.escape(quote_currency), symbol):
        raise ValueError('Expected a MEXC contract for the requested settlement currency')
    return symbol


def value(raw: object) -> Decimal:
    return positive(decimal_string(raw))


def parse(item: Row, *, quote_currency: str = 'USDT') -> dm.Instrument:
    name = normalize(text(item.get('symbol')), quote_currency=quote_currency)
    base = text(item.get('baseCoin'))
    if (
        name != base + '_' + quote_currency
        or item.get('quoteCoin') != quote_currency
        or item.get('settleCoin') != (base if quote_currency == 'USD' else quote_currency)
        or item.get('state') != 0
        or item.get('futureType') != 1
        or item.get('apiAllowed') is not True
        or item.get('positionOpenType') not in (1, 2, 3)
    ):
        raise CatalogExclusionError('unavailable', 'Unavailable MEXC contract')
    lot = value(item.get('volUnit'))
    minimum = value(item.get('minVol'))
    maximum = value(item.get('maxVol'))
    return dm.Instrument(
        venue='mexc',
        quote=quote_currency,
        settle=base if quote_currency == 'USD' else quote_currency,
        product='coin_perpetual'
        if quote_currency == 'USD'
        else quote_currency.lower() + '_perpetual',
        inverse=quote_currency == 'USD',
        contract_value_currency='USD' if quote_currency == 'USD' else None,
        symbol=name,
        base=base,
        quantity_unit=m.QuantityUnit.CONTRACT,
        contract_size=value(item.get('contractSize')),
        price_tick=value(item.get('priceUnit')),
        step=lot,
        minimum=minimum,
        market_min=minimum,
        market_step=lot,
        market_max=maximum,
        limit_max=value(item.get('limitMaxVol', item.get('maxVol'))),
    )


async def instruments() -> list[Row]:
    return rows(await public(CONTRACT + 'detail/country'))


async def instrument(symbol: str, *, quote_currency: str = 'USDT') -> dm.Instrument:
    result = parse(
        row(await public(CONTRACT + 'detail/country', symbol=symbol)), quote_currency=quote_currency
    )
    if result.symbol != symbol:
        raise ValueError('MEXC product mismatch')
    return result


async def ticker(symbol: str) -> Row:
    item = row(await public(CONTRACT + 'ticker', symbol=symbol))
    if item.get('symbol') != symbol:
        raise ValueError('MEXC ticker mismatch')
    return {
        'lastPrice': format(value(item.get('lastPrice')), 'f'),
        'markPrice': format(value(item.get('fairPrice')), 'f'),
        'indexPrice': format(value(item.get('indexPrice')), 'f'),
        'timestamp': epoch_ms(item.get('timestamp')),
        'openInterest': decimal_string(item.get('holdVol')),
    }


async def reference(symbol: str, *, index: bool) -> tuple[object, object]:
    tick = await ticker(symbol)
    return tick['indexPrice' if index else 'markPrice'], tick['timestamp']


async def interest(symbol: str) -> Row:
    tick = await ticker(symbol)
    return observation(symbol, symbol, tick['openInterest'], tick['timestamp'])


async def funding(req: m.GetFundingRate | m.GetFundingRateHistory) -> list[Row]:
    symbol = req.symbol
    limit = req.limit if isinstance(req, m.GetFundingRateHistory) else None
    if limit is None:
        item = row(await public(CONTRACT + 'funding_rate/' + symbol))
        if item.get('symbol') != symbol:
            raise ValueError('Unexpected funding symbol')
        return [
            entry(
                decimal_string(item.get('fundingRate')),
                item.get('nextSettleTime'),
                'fundingRate',
                kind='latest',
            )
        ]
    page = row(
        await public(CONTRACT + 'funding_rate/history', symbol=symbol, page_num=1, page_size=limit)
    )
    data = rows(page.get('resultList'))
    if any(i.get('symbol') != symbol for i in data):
        raise ValueError('Unexpected funding symbol')
    return [
        entry(decimal_string(i.get('fundingRate')), i.get('settleTime'), 'fundingRate')
        for i in data
    ]


async def candles(req: m.GetCandles) -> list[Row]:
    symbol, interval, limit = req.symbol, req.interval, req.limit
    window = req.window()
    params = (
        {'start': window[0] // 1000, 'end': (window[1] - 1) // 1000} if window else {'limit': limit}
    )
    raw = row(await public(CONTRACT + 'kline/' + symbol, interval=INTERVALS[interval], **params))
    columns = []
    for key in ('time', 'open', 'high', 'low', 'close', 'vol', 'amount'):
        column = raw.get(key)
        if type(column) is not list:
            raise ValueError('Expected MEXC candle column')
        columns.append(column)
    items = [
        candle([str(item[0]) + '000', *[decimal_string(v) for v in item[1:]]])
        for item in zip(*columns, strict=True)
    ]
    return base_turnover(items) if symbol.endswith('_USD') else items


async def book(req: m.GetOrderBook, *, spot: bool = False) -> Row:
    data = row(
        await public(SPOT + 'depth', symbol=req.symbol, limit=req.limit)
        if spot
        else await public(CONTRACT + 'depth/' + req.symbol, limit=req.limit)
    )
    return snapshot(
        req,
        data.get('bids'),
        data.get('asks'),
        data.get('timestamp'),
        data.get('lastUpdateId' if spot else 'version'),
    )


async def trades(req: m.GetRecentTrades, *, spot: bool = False) -> Row:
    if spot:
        data = rows(await public(SPOT + 'trades', symbol=req.symbol, limit=req.limit))
        if any(type(i.get('isBuyerMaker')) is not bool for i in data):
            raise ValueError('Missing taker direction')
        return report(
            req,
            [
                trade(
                    req,
                    i.get('symbol', req.symbol),
                    i.get('id'),
                    i.get('price'),
                    i.get('qty'),
                    'sell' if i['isBuyerMaker'] else 'buy',
                    i.get('time'),
                    allow_missing_id=True,
                )
                for i in data
            ],
        )
    data = rows(await public(CONTRACT + 'deals/' + req.symbol, limit=req.limit))
    return report(
        req,
        [
            trade(
                req,
                req.symbol,
                i.get('i'),
                i.get('p'),
                i.get('v'),
                {1: 'buy', 2: 'sell'}.get(i.get('T')),
                i.get('t'),
                allow_missing_id=True,
            )
            for i in data
        ],
    )
