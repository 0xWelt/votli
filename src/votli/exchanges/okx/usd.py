"""USD delivery markets share a public book across possible account settlement choices."""

import re
from typing import Literal

from votli.core import models as m
from votli.core.transport import Network
from votli.core.values import Row, epoch_ms, positive
from votli.exchanges.okx import client as api
from votli.exchanges.okx.adapter import OKX, show_query
from votli.products.derivatives import models as dm
from votli.products.derivatives.capabilities import DerivativeCapabilities
from votli.products.market.catalog import CatalogExclusionError
from votli.products.market.expiry import calendar, expiry


type Rule = Literal['normal', 'xperp', 'pre_market']


class Instrument(dm.Instrument):
    rule_type: Rule
    underlying: str
    family: str


class OKXUSD(OKX):
    product = 'usd_futures'
    network_scope = Network(frozenset({api.HOST}))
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
                m.GetMarkPrice,
                m.GetIndexPrice,
            }
        ),
        order_client_lookup=False,
        order_margin_modes=(),
        candle_window=True,
        candle_intervals=OKX.capabilities.candle_intervals,
        candle_limit=OKX.capabilities.candle_limit,
        recent_trades_limit=OKX.capabilities.recent_trades_limit,
        book_limit=OKX.capabilities.book_limit,
    )

    @staticmethod
    def normalize_symbol(symbol: str) -> str:
        if not re.fullmatch('[A-Z0-9]{1,24}-USD_UM(?:_XPERP)?-[0-9]{6}', symbol):
            raise ValueError('Expected the full OKX USD linear futures symbol')
        calendar(symbol[-6:])
        return symbol

    @staticmethod
    async def _instruments() -> list[Row]:
        return await api.get(api.INSTRUMENTS, instType='FUTURES')

    @classmethod
    def _parse_instrument(cls, data: Row) -> Instrument:
        if (
            data.get('instType') != 'FUTURES'
            or data.get('ctType') != 'linear'
            or data.get('settleCcy') != 'USD'
        ):
            raise CatalogExclusionError('product', 'Different OKX futures type')
        if data.get('state') != 'live':
            raise CatalogExclusionError('unavailable', 'Inactive OKX futures contract')
        symbol = cls.normalize_symbol(str(data.get('instId')))
        family, code = symbol.rsplit('-', 1)
        base = family.partition('-')[0]
        underlying = base + '-USD'
        allowed: tuple[Rule, ...] = (
            ('xperp', 'pre_market') if family.endswith('_XPERP') else ('normal',)
        )
        rule = next((r for r in allowed if r == data.get('ruleType')), None)
        if (
            rule is None
            or data.get('instFamily') != family
            or data.get('uly') != underlying
            or data.get('ctValCcy') != base
        ):
            raise ValueError('Inconsistent OKX USD contract identity')
        minimum = positive(data.get('minSz'))
        step = positive(data.get('lotSz'))
        limit = positive(data.get('maxLmtSz'))
        market = positive(data.get('maxMktSz'))
        if minimum % step or min(limit, market) < minimum:
            raise ValueError('Invalid OKX USD lot rules')
        return Instrument(
            venue=cls.name,
            product=cls.product,
            symbol=symbol,
            base=base,
            quote='USD',
            settle='USD',
            family=family,
            underlying=underlying,
            rule_type=rule,
            expires_at=expiry(data.get('expTime'), code),
            trading_status='live',
            contract_value_currency=base,
            quantity_unit=m.QuantityUnit.CONTRACT,
            contract_size=positive(data.get('ctVal')) * positive(data.get('ctMult')),
            price_tick=positive(data.get('tickSz')),
            minimum=minimum,
            step=step,
            limit_max=limit,
            market_max=market,
            market_step=step,
            market_min=minimum,
        )

    @classmethod
    async def _instrument(cls, symbol: str) -> Instrument:
        raw = api.one(await api.get(api.INSTRUMENTS, instType='FUTURES', instId=symbol))
        if raw.get('instId') != symbol:
            raise ValueError('Unexpected OKX USD futures listing')
        return cls._parse_instrument(raw)

    @staticmethod
    async def _read(args: dm.ReadRequest) -> int:
        if not isinstance(args, m.GetTicker):
            raise TypeError('Expected a public ticker')
        spec = await OKXUSD._instrument(args.symbol)
        item = api.one(await api.get(api.TICKER, instId=args.symbol))
        if (
            item.get('instType') != 'FUTURES'
            or item.get('instId') != args.symbol
            or item.get('instFamily', spec.family) != spec.family
            or item.get('settleCcy', 'USD') != 'USD'
        ):
            raise ValueError('Unexpected OKX USD futures ticker')
        positive(item.get('last'))
        epoch_ms(item.get('ts'))
        return show_query(args, [item])
