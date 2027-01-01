"""KuCoin derivatives and shared public market data."""

import re
import time

from votli.core import models as m
from votli.core.rest import decimal_string, row, rows, text
from votli.core.values import Row, epoch_ms, positive
from votli.exchanges.kucoin.client import public
from votli.products.derivatives import models as dm
from votli.products.market.book import snapshot
from votli.products.market.candles import candle
from votli.products.market.expiry import expiry
from votli.products.market.funding import entry
from votli.products.market.interest import observation
from votli.products.market.prints import report, trade


INTERVALS = {
    '1m': 1,
    '5m': 5,
    '15m': 15,
    '30m': 30,
    '1h': 60,
    '2h': 120,
    '4h': 240,
    '8h': 480,
    '12h': 720,
    '1d': 1440,
    '1w': 10080,
}
CASH = {
    '1m': '1min',
    '3m': '3min',
    '5m': '5min',
    '15m': '15min',
    '30m': '30min',
    '1h': '1hour',
    '2h': '2hour',
    '4h': '4hour',
    '6h': '6hour',
    '8h': '8hour',
    '12h': '12hour',
    '1d': '1day',
    '1w': '1week',
}


def normalize(symbol: str, *, quote_currency: str = 'USDT', dated: bool = False) -> str:
    suffix = 'M[HMUZ][0-9]{2}' if dated else re.escape(quote_currency) + 'M'
    if not re.fullmatch(r'[A-Z0-9]{1,32}' + suffix, symbol):
        raise ValueError('Expected a native KuCoin contract for this product')
    return symbol


def parse(item: Row, *, quote_currency: str = 'USDT', dated: bool = False) -> dm.Instrument:
    symbol = normalize(text(item.get('symbol')), quote_currency=quote_currency, dated=dated)
    base = text(item.get('baseCurrency'))
    if (
        (symbol[:-4] != base if dated else symbol != base + quote_currency + 'M')
        or item.get('quoteCurrency') != quote_currency
        or item.get('settleCurrency') != (base if quote_currency == 'USD' else quote_currency)
        or item.get('isInverse') is not (quote_currency == 'USD')
        or 'expireDate' not in item
        or (not dated and item['expireDate'] is not None)
        or (dated and (quote_currency != 'USD' or item.get('settleDate') != item['expireDate']))
        or item.get('status') != 'Open'
    ):
        raise ValueError('Unavailable KuCoin contract')
    deadline = expiry(item['expireDate'], symbol[-3:]) if dated else None
    series = 'coin' if quote_currency == 'USD' else quote_currency.lower()
    lot = positive(decimal_string(item.get('lotSize')))
    multiplier = decimal_string(item.get('multiplier'))
    if multiplier.startswith('-') != (quote_currency == 'USD'):
        raise ValueError('KuCoin multiplier direction mismatch')
    return dm.Instrument(
        venue='kucoin',
        quote=quote_currency,
        settle=base if quote_currency == 'USD' else quote_currency,
        product=series + ('_futures' if dated else '_perpetual'),
        expires_at=deadline,
        trading_status='Open' if dated else None,
        inverse=quote_currency == 'USD',
        contract_value_currency='USD' if quote_currency == 'USD' else None,
        symbol=symbol,
        base=base,
        quantity_unit=m.QuantityUnit.CONTRACT,
        contract_size=positive(multiplier.removeprefix('-')),
        price_tick=positive(decimal_string(item.get('tickSize'))),
        minimum=lot,
        step=lot,
        market_step=lot,
        market_min=lot,
        market_max=positive(decimal_string(item.get('marketMaxOrderQty'))),
        limit_max=positive(decimal_string(item.get('maxOrderQty'))),
    )


async def instruments() -> list[Row]:
    return rows(await public('/api/v1/contracts/active'))


async def info(symbol: str) -> Row:
    data = row(await public('/api/v1/contracts/' + symbol))
    if data.get('symbol') != symbol:
        raise ValueError('KuCoin product mismatch')
    return data


async def instrument(
    symbol: str, *, quote_currency: str = 'USDT', dated: bool = False
) -> dm.Instrument:
    return parse(await info(symbol), quote_currency=quote_currency, dated=dated)


async def ticker(symbol: str) -> Row:
    data = await info(symbol)
    return {
        'lastPrice': decimal_string(data.get('lastTradePrice')),
        'markPrice': decimal_string(data.get('markPrice')),
        'indexPrice': decimal_string(data.get('indexPrice')),
        'receivedAt': time.time_ns() // 1_000_000,
    }


async def reference(symbol: str, *, index: bool) -> tuple[object, object]:
    data = await info(symbol)
    return decimal_string(data.get('indexPrice' if index else 'markPrice')), None


async def interest(symbol: str) -> Row:
    data = await info(symbol)
    return observation(symbol, data['symbol'], data.get('openInterest'), None)


async def funding(req: m.GetFundingRate | m.GetFundingRateHistory) -> list[Row]:
    symbol = req.symbol
    if isinstance(req, m.GetFundingRate):
        item = row(await public(f'/api/v1/funding-rate/{symbol}/current'))
        if not re.fullmatch(r'\.' + re.escape(symbol) + r'FPI\d+H', text(item.get('symbol'))):
            raise ValueError('Funding index mismatch')
        return [
            entry(
                decimal_string(item.get('value')), item.get('fundingTime'), 'value', kind='latest'
            )
        ]
    now = time.time_ns() // 1_000_000
    window = req.window()
    start, end = window or (now - 30 * 86400000, now + 1)
    items = rows(
        await public(
            '/api/v1/contract/funding-rates', symbol=symbol, **{'from': start, 'to': end - 1}
        )
    )
    if any(i.get('symbol') != symbol for i in items):
        raise ValueError('Unexpected funding symbol')
    if window:
        times = {epoch_ms(i.get('timepoint')) for i in items}
        if len(times) != len(items) or any(not start <= stamp < end for stamp in times):
            raise ValueError('Unexpected settlement outside the requested window or repeated time')
    items.sort(key=lambda i: epoch_ms(i.get('timepoint')), reverse=True)
    return [
        entry(decimal_string(i.get('fundingRate')), i.get('timepoint'), 'fundingRate')
        for i in items[: req.limit]
    ]


async def candles(req: m.GetCandles, *, spot: bool = False) -> list[Row]:
    symbol, interval, limit = req.symbol, req.interval, req.limit
    window = req.window()
    if spot:
        bounds = {'startAt': window[0] // 1000, 'endAt': window[1] // 1000} if window else {}
        raw = await public(
            '/api/v1/market/candles', spot=True, symbol=symbol, type=CASH[interval], **bounds
        )
    else:
        bounds = {'from': window[0], 'to': window[1] - 1} if window else {}
        raw = await public(
            '/api/v1/kline/query',
            spot=False,
            symbol=symbol,
            granularity=INTERVALS[interval],
            **bounds,
        )
    if type(raw) is not list:
        raise ValueError('Missing KuCoin candles')
    result = []
    for v in raw:
        if not isinstance(v, list) or len(v) != 7:
            raise ValueError('Malformed KuCoin candle')
        values = [decimal_string(t) for t in v]
        if spot:
            values = [values[0] + '000', values[1], values[3], values[4], values[2], *values[5:]]
        result.append(candle(values))
    if window:
        return result
    return sorted(result, key=lambda item: epoch_ms(item['openTime']))[-limit:]


def nanos(raw: object) -> int:
    if type(raw) is not int:
        raise ValueError('Expected nanoseconds')
    return epoch_ms(raw // 1_000_000)


async def book(req: m.GetOrderBook, *, spot: bool = False) -> Row:
    depth = 20 if req.limit <= 20 else 100
    path = '/api/v1/market/orderbook/level2_' if spot else '/api/v1/level2/depth'
    data = row(await public(path + str(depth), spot=spot, symbol=req.symbol))
    bids, asks = data.get('bids'), data.get('asks')
    if (
        data.get('symbol', req.symbol) != req.symbol
        or not isinstance(bids, list)
        or not isinstance(asks, list)
        or max(len(bids), len(asks)) > depth
    ):
        raise ValueError('Malformed KuCoin book')
    return snapshot(
        req,
        bids[: req.limit],
        asks[: req.limit],
        data.get('time') if spot else nanos(data.get('ts')),
        data.get('sequence'),
    )


async def trades(req: m.GetRecentTrades, *, spot: bool = False) -> Row:
    path = '/api/v1/market/histories' if spot else '/api/v1/trade/history'
    data = rows(await public(path, spot=spot, symbol=req.symbol))
    stamp = 'time' if spot else 'ts'
    data.sort(key=lambda i: nanos(i.get(stamp)), reverse=True)
    return report(
        req,
        [
            trade(
                req,
                i.get('symbol', req.symbol),
                i.get('tradeId'),
                i.get('price'),
                i.get('size'),
                i.get('side'),
                nanos(i.get(stamp)),
            )
            for i in data[: req.limit]
        ],
    )
