"""Kraken linear multi-collateral contracts use their own public REST host."""

import re
from datetime import datetime
from decimal import Decimal
from itertools import pairwise

from votli.core import models as m
from votli.core.rest import Call, decimal_string, one, row, rows, text
from votli.core.transport import Network
from votli.core.values import Row, epoch_ms, positive
from votli.products.derivatives import models as dm
from votli.products.derivatives.capabilities import DerivativeCapabilities
from votli.products.derivatives.public import PublicContract
from votli.products.market import book, prints
from votli.products.market.catalog import CatalogExclusionError
from votli.products.market.expiry import calendar, expiry
from votli.products.market.interest import observation


HOST = 'futures.kraken.com'


class Instrument(dm.Instrument):
    multi_collateral: bool = True
    post_only: bool
    mtf: bool
    tradfi: bool


def milliseconds(value: object) -> int:
    stamp = datetime.fromisoformat(text(value))
    if stamp.tzinfo is None:
        raise ValueError('Missing Kraken timestamp timezone')
    return epoch_ms(int(stamp.timestamp()) * 1000 + stamp.microsecond // 1000)


async def get(path: str, **params: str) -> Row:
    code, body = await Call('/derivatives/api/v3/' + path, dict(params)).send('https://' + HOST)
    result = row(body)
    if code != 200 or result.get('result') != 'success':
        raise ValueError('Kraken derivatives market request failed')
    return result


def market_pair(symbol: str) -> str:
    return symbol.split('_')[1][:-3] + ':USD'


async def ticker(symbol: str) -> tuple[Row, int]:
    response = await get('tickers/' + symbol)
    item = row(response.get('ticker'))
    tags = (
        ('perpetual',)
        if symbol.startswith('PF_')
        else ('day', 'week', 'month', 'quarter', 'semiannual')
    )
    if (
        item.get('symbol') != symbol
        or item.get('suspended') is not False
        or item.get('tag') not in tags
        or text(item.get('pair')).upper() != market_pair(symbol)
    ):
        raise ValueError('Kraken ticker does not match the active contract')
    return item, milliseconds(response.get('serverTime'))


def levels(values: object, *, bid: bool, limit: int) -> list[object]:
    if not isinstance(values, list) or any(
        not isinstance(pair, list) or len(pair) != 2 for pair in values
    ):
        raise ValueError('Expected Kraken price and size pairs')
    # The API describes best-first bids. Live REST snapshots also use ascending bids.
    prices = []
    for item in values:
        prices.append(positive(decimal_string(item[0])))
        positive(decimal_string(item[1]))
    if bid and len(prices) > 1 and prices[0] < prices[-1]:
        prices.reverse()
        values = values[::-1]
    if any((a <= b if bid else a >= b) for a, b in pairwise(prices)):
        raise ValueError('Unordered or duplicate Kraken book levels')
    return values[:limit]


class KrakenPerpetual(PublicContract):
    name = 'kraken'
    product = 'usd_perpetual'
    network_scope = Network(frozenset({HOST}))
    capabilities = DerivativeCapabilities(
        native_unit=m.QuantityUnit.CONTRACT,
        operations=frozenset(
            {
                m.GetInstruments,
                m.GetInstrument,
                m.GetTicker,
                m.GetIndexPrice,
                m.GetMarkPrice,
                m.GetOpenInterest,
                m.GetOrderBook,
                m.GetRecentTrades,
            }
        ),
        order_margin_modes=(),
        order_client_lookup=False,
        book_limit=None,
        recent_trades_limit=100,
    )

    @classmethod
    def normalize_symbol(cls, symbol: str) -> str:
        dated = cls.product == 'usd_futures'
        pattern = 'FF_[A-Z0-9]{1,32}USD_[0-9]{6}' if dated else 'PF_[A-Z0-9]{1,32}USD'
        if not re.fullmatch(pattern, symbol):
            raise ValueError('Expected an exact Kraken linear contract code')
        if dated:
            calendar(symbol[-6:])
        return symbol

    @staticmethod
    async def _instruments() -> list[Row]:
        return rows((await get('instruments')).get('instruments'))

    @classmethod
    async def _instrument(cls, symbol: str) -> Instrument:
        return cls._parse_instrument(
            one([item for item in await cls._instruments() if item.get('symbol') == symbol])
        )

    @classmethod
    def _parse_instrument(cls, item: Row) -> Instrument:
        dated = cls.product == 'usd_futures'
        symbol = text(item.get('symbol'))
        if (
            item.get('type') != 'flexible_futures'
            or item.get('quote') != 'USD'
            or not symbol.startswith('FF_' if dated else 'PF_')
        ):
            raise CatalogExclusionError('product', 'Another Kraken contract family')
        cls.normalize_symbol(symbol)
        if (
            item.get('tradeable') is not True
            or item.get('suspended') is not False
            or item.get('isExpired') is not False
        ):
            raise CatalogExclusionError('unavailable', 'Inactive Kraken market')
        base = text(item.get('base'))
        precision = item.get('contractValueTradePrecision')
        size = positive(decimal_string(item.get('contractSize')))
        if (
            not re.fullmatch('[a-zA-Z0-9]{1,32}', base)
            or item.get('pair') != base + ':USD'
            or market_pair(symbol) != ('XBT' if base == 'BTC' else base.upper()) + ':USD'
            or type(precision) is not int
            or abs(precision) > 18
            or size != 1
        ):
            raise ValueError('Unexpected contract size, precision or currency')
        lot = Decimal(10) ** -precision
        deadline = item.get('lastTradingTime')
        if not dated and deadline is not None:
            raise ValueError('Unexpected perpetual trading deadline')
        post_only, mtf, tradfi = item.get('postOnly'), item.get('mtf'), item.get('tradfi')
        if type(post_only) is not bool or type(mtf) is not bool or type(tradfi) is not bool:
            raise ValueError('Missing Kraken contract flags')
        return Instrument(
            venue=cls.name,
            product=cls.product,
            symbol=symbol,
            base=base,
            quote='USD',
            settle='USD',
            contract_value_currency=base,
            contract_size=size,
            quantity_unit=m.QuantityUnit.CONTRACT,
            trading_status='live',
            expires_at=expiry(milliseconds(deadline), symbol[-6:]) if dated else None,
            price_tick=positive(decimal_string(item.get('tickSize'))),
            minimum=lot,
            step=lot,
            market_min=lot,
            market_step=lot,
            limit_max=None,
            market_max=None,
            post_only=post_only,
            mtf=mtf,
            tradfi=tradfi,
        )

    @staticmethod
    async def _ticker(spec: dm.Instrument) -> Row:
        item, seen = await ticker(spec.symbol)
        if not any(key in item for key in ('bid', 'ask', 'last')):
            raise ValueError('Missing Kraken market prices')
        data: Row = {'ts': seen}
        for k in ('bid', 'ask', 'last'):
            if k in item:
                data[k] = book.decimal_text(item[k])
        if 'last' in item:
            data['lastTime'] = milliseconds(item.get('lastTime'))
        return data

    @staticmethod
    async def _reference(symbol: str, *, index: bool) -> tuple[object, object]:
        item, seen = await ticker(symbol)
        return book.decimal_text(item.get('indexPrice' if index else 'markPrice')), seen

    @staticmethod
    async def _interest(symbol: str) -> Row:
        item, seen = await ticker(symbol)
        return observation(symbol, item['symbol'], item.get('openInterest'), seen)

    @staticmethod
    async def _book(req: m.GetOrderBook) -> Row:
        reply = await get('orderbook', symbol=req.symbol)
        data = row(reply.get('orderBook'))
        if data.get('symbol', req.symbol) != req.symbol:
            raise ValueError('Unexpected Kraken order book')
        return book.snapshot(
            req,
            levels(data.get('bids'), bid=True, limit=req.limit),
            levels(data.get('asks'), bid=False, limit=req.limit),
            milliseconds(reply.get('serverTime')),
        )

    @staticmethod
    async def _trades(req: m.GetRecentTrades) -> Row:
        entries = rows((await get('history', symbol=req.symbol)).get('history'))
        trades: dict[int, Row] = {}
        for item in entries:
            sequence = text(item.get('sequence_id'))
            if not re.fullmatch('[1-9][0-9]{0,31}', sequence) or int(sequence) in trades:
                raise ValueError('Invalid Kraken trade sequence')
            trades[int(sequence)] = prints.trade(
                req,
                item.get('symbol', req.symbol),
                sequence,
                item.get('price'),
                item.get('size'),
                item.get('side'),
                milliseconds(item.get('time')),
            )
        return prints.report(req, [trades[k] for k in sorted(trades, reverse=True)[: req.limit]])


class KrakenFutures(KrakenPerpetual):
    product = 'usd_futures'
