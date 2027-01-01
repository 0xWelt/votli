"""Dated CDE contracts on the public Advanced Trade API."""

import re
from decimal import Decimal

from votli.core import models as m
from votli.core.rest import one, row, text
from votli.core.transport import Network
from votli.core.values import Row, number, positive
from votli.exchanges.coinbase import client, market
from votli.products.derivatives import models as dm
from votli.products.derivatives.capabilities import DerivativeCapabilities
from votli.products.derivatives.public import PublicContract
from votli.products.market.catalog import CatalogExclusionError
from votli.products.market.expiry import calendar, expiry
from votli.products.market.interest import observation


class Instrument(dm.Instrument):
    exchange: str = 'cde'
    product_venue: str = 'FCM'
    view_only: bool
    session_open: bool
    last_price: Decimal | None
    open_interest: Decimal | None


def session_state(item: Row) -> str:
    session = row(item.get('fcm_trading_session_details'))
    value = text(session.get('session_state'))
    prefix = 'FCM_TRADING_SESSION_STATE_'
    state = value.removeprefix(prefix)
    if (
        not value.startswith(prefix)
        or state not in ('OPEN', 'CLOSE', 'HALTED', 'PRE_OPEN', 'PRE_OPEN_NO_CANCEL')
        or session.get('is_session_open') is not (state == 'OPEN')
    ):
        raise ValueError('Unconfirmed CDE trading session')
    return state


class CoinbaseFutures(PublicContract):
    name = 'coinbase'
    product = 'usd_futures'
    network_scope = Network(frozenset({client.HOST}))
    capabilities = DerivativeCapabilities(
        native_unit=m.QuantityUnit.CONTRACT,
        operations=frozenset(
            {
                m.GetInstrument,
                m.GetInstruments,
                m.GetTicker,
                m.GetOrderBook,
                m.GetRecentTrades,
                m.GetCandles,
                m.GetOpenInterest,
            }
        ),
        order_margin_modes=(),
        order_client_lookup=False,
        book_limit=100,
        recent_trades_limit=100,
        candle_window=True,
        candle_intervals=tuple(market.INTERVALS),
        candle_limit=350,
    )
    _book = staticmethod(market.book)
    _candles = staticmethod(market.candles)

    @staticmethod
    def normalize_symbol(symbol: str) -> str:
        if not re.fullmatch('[A-Z0-9]{1,24}-[0-9]{2}[A-Z]{3}[0-9]{2}-CDE', symbol):
            raise ValueError('Expected the full Coinbase CDE delivery code')
        calendar(symbol.split('-')[1])
        return symbol

    @staticmethod
    async def _instruments() -> list[Row]:
        return await market.catalog(None, product_type='FUTURE')

    @classmethod
    async def _instrument(cls, symbol: str) -> Instrument:
        item = one(await market.catalog(symbol, product_type='FUTURE'))
        if item.get('product_id') != symbol:
            raise ValueError('Unexpected CDE delivery series')
        return cls._parse_instrument(item)

    @classmethod
    def _parse_instrument(cls, item: Row) -> Instrument:
        if (
            item.get('product_type') != 'FUTURE'
            or item.get('product_venue') != 'FCM'
            or item.get('quote_currency_id') != 'USD'
        ):
            raise CatalogExclusionError('product', 'Expected a USD futures brokerage product')
        detail = row(item.get('future_product_details'))
        # A perpetual-style contract may also carry EXPIRING and a dated symbol.
        if (
            detail.get('venue') != 'cde'
            or detail.get('risk_managed_by') != 'MANAGED_BY_FCM'
            or detail.get('contract_expiry_type') != 'EXPIRING'
            or 'funding_interval' not in detail
            or detail['funding_interval'] is not None
            or detail.get('funding_time') is not None
            or detail.get('funding_rate') not in ('', None)
        ):
            raise CatalogExclusionError('product', 'Expected a dated CDE contract without funding')
        if item.get('is_disabled') is not False or item.get('trading_disabled') is not False:
            raise CatalogExclusionError('unavailable', 'Disabled CDE series')
        symbol = cls.normalize_symbol(text(item.get('product_id')))
        series, code, _ = symbol.split('-')
        base = text(detail.get('contract_root_unit'))
        view_only = item.get('view_only')
        if (
            detail.get('contract_code') != series
            or not re.fullmatch('[A-Z0-9]{1,32}', base)
            or type(view_only) is not bool
        ):
            raise ValueError('Inconsistent CDE product identity')
        session = session_state(item)
        deadline = expiry(market.milliseconds(detail.get('contract_expiry')), code)
        minimum = positive(item.get('base_min_size'))
        maximum = positive(item.get('base_max_size'))
        step = positive(item.get('base_increment'))
        if step % Decimal(1) or minimum % step or maximum < minimum or maximum % step:
            raise ValueError('Invalid CDE contract sizes')
        price = item.get('price')
        interest = detail.get('open_interest')
        return Instrument(
            venue=cls.name,
            product=cls.product,
            symbol=symbol,
            base=base,
            quote='USD',
            settle='USD',
            view_only=view_only,
            session_open=session == 'OPEN',
            trading_status=session,
            expires_at=deadline,
            quantity_unit=m.QuantityUnit.CONTRACT,
            contract_size=positive(detail.get('contract_size')),
            price_tick=positive(item.get('price_increment')),
            step=step,
            minimum=minimum,
            limit_max=maximum,
            market_min=minimum,
            market_max=maximum,
            market_step=step,
            last_price=positive(price) if price not in ('', None) else None,
            open_interest=number(interest) if interest not in ('', None) else None,
        )

    @staticmethod
    async def _ticker(spec: dm.Instrument) -> Row:
        if not isinstance(spec, Instrument) or spec.last_price is None:
            raise ValueError('No last CDE price')
        return {
            'lastPrice': format(spec.last_price, 'f'),
            'session': spec.trading_status,
            'viewOnly': spec.view_only,
        }

    @staticmethod
    async def _trades(req: m.GetRecentTrades) -> Row:
        return await market.prints(req, exchange='cde')

    async def _statistics(
        self,
        request: m.GetOpenInterest | dm.GetLongShortRatio | dm.GetPositionTiers,
        spec: dm.Instrument,
    ) -> Row:
        if (
            not isinstance(request, m.GetOpenInterest)
            or not isinstance(spec, Instrument)
            or spec.open_interest is None
        ):
            raise ValueError('No CDE open interest')
        return {
            'action': request.operation,
            'instId': spec.symbol,
            'baseUnit': spec.base,
            'quoteUnit': spec.quote,
            'data': [observation(request.symbol, spec.symbol, spec.open_interest, None)],
        }
