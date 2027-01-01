"""Native option series. Never substitute index, strike or volatility for the premium."""

import re
from abc import abstractmethod
from dataclasses import dataclass
from decimal import Decimal
from typing import TYPE_CHECKING, ClassVar, Literal, TypedDict, Unpack

from pydantic import Field

from votli.auth.terminal import require_terminal
from votli.core import models as m
from votli.core.errors import UnsupportedError
from votli.core.events import emit
from votli.core.exchange import Operation, Registry
from votli.core.rest import decimal_string, rows, text
from votli.core.values import Row, epoch_ms, number, positive
from votli.products.derivatives import account, base
from votli.products.derivatives import models as dm
from votli.products.derivatives.base import Derivative
from votli.products.derivatives.capabilities import DerivativeCapabilities
from votli.products.derivatives.orders import Orders
from votli.products.market.catalog import discover
from votli.products.market.expiry import calendar, expiry


if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from votli.products.derivatives.orders import Leg


@dataclass(frozen=True)
class Series:
    symbol: str
    base: str
    family: str
    date: str
    strike: Decimal
    kind: Literal['call', 'put']
    premium: str
    strike_currency: str

    def verify(self, stamp: object, strike: object, kind: object) -> int:
        if self.strike != positive(decimal_string(strike)) or kind != self.kind:
            raise ValueError('Strike or option type mismatch')
        return expiry(stamp, self.date)

    def description(self) -> Row:
        return {
            'underlying': self.family,
            'expiryCode': self.date,
            'optionType': self.kind,
            'strikePrice': format(self.strike, 'f'),
            'strikeCurrency': self.strike_currency,
            'premiumCurrency': self.premium,
        }


def series(venue: str, symbol: str) -> Series:
    parts = symbol.split('-')
    if venue == 'okx' and len(parts) == 5 and parts[1] in ('USD', 'USD_UM'):
        base, book, day, strike, right = parts
        family = base + '-' + book
        premium = base if book == 'USD' else 'USD'
        currency = 'USD'
    elif venue == 'bybit' and len(parts) == 5 and parts[-1] == 'USDT':
        base, day, strike, right, premium = parts
        family = base + 'USDT'
        currency = premium
    elif venue == 'binance' and len(parts) == 4:
        base, day, strike, right = parts
        family = base + 'USDT'
        premium = currency = 'USDT'
    elif (
        venue == 'gate'
        and len(parts) == 4
        and parts[0].endswith('_USDT')
        and parts[1].startswith('20')
    ):
        family, year, strike, right = parts
        day = year[2:]
        base = family[:-5]
        premium = currency = 'USDT'
    else:
        raise ValueError('Expected an exact native option code')
    day_format = r'[1-9][0-9]?[A-Z]{3}[0-9]{2}' if venue == 'bybit' else '[0-9]{6}'
    if (
        not re.fullmatch('[A-Z0-9]{1,24}', base)
        or not re.fullmatch(day_format, day)
        or right not in ('C', 'P')
    ):
        raise ValueError('Invalid option series')
    calendar(day)
    return Series(
        symbol,
        base,
        family,
        day,
        positive(strike),
        'call' if right == 'C' else 'put',
        premium,
        currency,
    )


def bands(raw: object, *, lower: str, upper: str, tick: str) -> tuple[m.PriceBand, ...]:
    result = []
    expected = Decimal(0)
    for item in rows(raw):
        lo, hi = number(item.get(lower)), item.get(upper)
        end = None if hi == '' else positive(hi)
        if lo != expected or (end is not None and end <= lo):
            raise ValueError('Discontinuous option price bands')
        result.append(m.PriceBand(minimum=lo, maximum=end, tick=positive(item.get(tick))))
        expected = end
    if not result:
        raise ValueError('Missing option price bands')
    return tuple(result)


def check_price(spec: dm.OptionInstrument, price: Decimal) -> None:
    if (spec.minimum_price is not None and price < spec.minimum_price) or (
        spec.maximum_price is not None and price > spec.maximum_price
    ):
        raise ValueError('Premium outside native limits')
    tick = spec.price_tick
    if spec.price_bands:
        band = next(
            (
                i
                for i in spec.price_bands
                if i.minimum <= price and (i.maximum is None or price < i.maximum)
            ),
            None,
        )
        if not band:
            raise ValueError('Premium outside tick bands')
        tick = band.tick
    if price % tick:
        raise ValueError('Off-grid option premium')


def exposure(request: dm.PlaceOrder | dm.PlaceBatchOrders, size: Decimal) -> None:
    if size and (size > 0) != (request.position_side == 'long'):
        raise ValueError('Conflicting net option position')
    if (
        isinstance(request, dm.PlaceOrder)
        and request.action == 'close'
        and positive(request.quantity) > abs(size)
    ):
        raise ValueError('Insufficient option position')


def net(value: object) -> Decimal:
    raw = decimal_string(value)
    return -number(raw[1:]) if raw.startswith('-') else number(raw)


class NativeLimits(TypedDict, total=False):
    candle_window: bool
    tier_margin_mode: bool
    order_client_input: bool
    order_history_window_days: int
    fill_history_window_days: int
    fill_history_retention_months: int
    order_history_retention_days: int
    position_history_kind: Literal['updates', 'position_history', 'position_close']
    attached_protection: bool
    attached_market_only: bool
    attached_full_position: bool
    attached_default_trigger: Literal['last', 'mark']
    partial_amend: bool
    amend_unfilled_only: bool
    amend_batch_limit: int
    batch_limit: int
    cancel_limit: int | None
    cancel_all_kinds: tuple[m.CancelKind, ...]
    close_position_method: Literal['close-order']


def capabilities(
    *,
    unit: m.QuantityUnit,
    extra: tuple[type[m.Request], ...] = (),
    client_lookup: bool = True,
    explicit_unit: bool = False,
    native_margin: bool = True,
    require_base: bool = True,
    market_order: bool = False,
    balance_asset: bool = False,
    reduce_only: bool = True,
    intervals: tuple[str, ...] = (),
    candle_limit: int = 0,
    depth: int = 100,
    recent: int = 100,
    tif: tuple[m.TimeInForce, ...] = ('gtc', 'ioc', 'fok'),
    **limits: Unpack[NativeLimits],
) -> DerivativeCapabilities:
    operations: set[type[m.Request]] = {
        m.GetInstrument,
        m.GetInstruments,
        m.GetOrderBook,
        m.GetRecentTrades,
        m.GetTicker,
        m.GetIndexPrice,
        m.GetMarkPrice,
        m.GetOpenInterest,
        m.GetBalance,
        m.GetPositions,
        m.GetOpenOrders,
        m.GetOrder,
        m.GetFills,
    }
    operations.update((dm.PlaceOrder, dm.CancelOrder, *extra))
    if limits.get('position_history_kind'):
        operations.add(dm.GetPositionHistory)
    if intervals:
        operations.add(m.GetCandles)
    limits.setdefault('cancel_limit', 1)
    return DerivativeCapabilities(
        native_unit=unit,
        explicit_unit=explicit_unit,
        operations=frozenset(operations),
        catalog_base_required=require_base,
        position_modes=('one-way',),
        order_margin_modes=('native',) if native_margin else ('cross', 'isolated'),
        balance_asset_required=balance_asset,
        market_order=market_order,
        limit_order=True,
        post_only=True,
        order_client_lookup=client_lookup,
        reduce_only=reduce_only,
        time_in_force=tif,
        **limits,
        candle_intervals=intervals,
        candle_limit=candle_limit,
        book_limit=depth,
        recent_trades_limit=recent,
    )


def metric(value: object) -> str | None:
    """Preserve signed sensitivities beyond the precision of an order price."""
    if value is None or value == '':
        return None
    raw = text(value)
    if not re.fullmatch(r'-?[0-9]{1,40}(?:[.][0-9]{1,64})?', raw):
        raise ValueError('Invalid option metric')
    return raw


class GetGreeks(m.Request):
    """Read account sensitivities aggregated by the venue for one asset or all assets."""

    asset: str | None = Field(default=None, pattern=r'^[A-Z0-9]{1,32}$')


def account_greeks(
    items: list[Row],
    asset: str | None,
    *,
    currency: str,
    fields: tuple[str, ...],
    stamp: str | None = None,
) -> list[Row]:
    seen: set[str] = set()
    result: list[Row] = []
    for item in items:
        coin = text(item.get(currency))
        if (
            not re.fullmatch('[A-Z0-9]{1,32}', coin)
            or (asset and coin != asset)
            or coin in seen
            or not any(key in item for key in fields)
        ):
            raise ValueError('Invalid account Greek record')
        seen.add(coin)
        result.append(
            {
                'asset': coin,
                'timestamp': epoch_ms(item.get(stamp)) if stamp else None,
                **{key: metric(item.get(key)) for key in fields},
            }
        )
    return result


class GetOptionSummary(m.Symbol):
    """Inspect one contract's Greeks, volatility and forward price."""


OPERATIONS: Registry = {group: dict(actions) for group, actions in base.OPERATIONS.items()}


class Market(base.Market):
    _registry = OPERATIONS
    get_option_summary = Operation(GetOptionSummary)


class Account(base.Account):
    _registry = OPERATIONS
    get_greeks = Operation(GetGreeks)


class Trade(base.Trade):
    _registry = OPERATIONS


class Options[AccountT: account.Account = Account](Derivative[AccountT]):
    product = 'option'
    operations = OPERATIONS
    market_type = Market
    account_type = Account
    trade_type = Trade
    chain: ClassVar[Callable[[str], Awaitable[list[Row]]]]

    @classmethod
    def normalize_symbol(cls, symbol: str) -> str:
        return series(cls.name, symbol).symbol

    @staticmethod
    async def _permissions() -> int:
        raise UnsupportedError('get_permissions')

    @staticmethod
    async def _summary(_spec: dm.OptionInstrument, /) -> Row:
        raise UnsupportedError('get_option_summary')

    @staticmethod
    async def _greeks(_asset: str | None, /) -> Row:
        raise UnsupportedError('get_greeks')

    async def _dispatch(self, request: m.Request) -> int:
        if isinstance(request, GetGreeks):
            require_terminal()
            emit(
                venue=self.name,
                action=request.operation,
                scope='account_asset',
                asset=request.asset,
                **await self._greeks(request.asset),
            )
            return 0
        if isinstance(request, GetOptionSummary):
            spec = await self._instrument(request.symbol)
            emit(
                venue=self.name,
                action=request.operation,
                instId=spec.symbol,
                **await self._summary(spec),
            )
            return 0
        return await super()._dispatch(request)

    async def _catalog(self, request: m.GetInstruments) -> Row:
        base = (request.base or '').upper()
        if base and not re.fullmatch('[A-Z0-9]{1,24}', base):
            raise ValueError('Invalid underlying')
        return discover(self._parse_instrument, request, await type(self).chain(base))

    def _order_context(self, request: m.Request, event: Row) -> None:
        super()._order_context(request, event)
        if isinstance(request, GetGreeks):
            event.pop('quantityUnit', None)
        if isinstance(request, m.Symbol):
            code = series(self.name, request.symbol)
            event.update(code.description())
            if isinstance(request, m.Archive):
                if event.get('settle', code.premium) != code.premium:
                    raise ValueError('Unexpected option settlement currency')
                event['settle'] = code.premium
            if isinstance(request, dm.PlaceOrder) and request.protect_full_position:
                event.update(
                    protectionScope='position',
                    protectionVerified=False,
                    attachedToOrder=True,
                    triggerBasis=self.capabilities.attached_default_trigger,
                    protectionOrderType='market',
                )
            if isinstance(request, dm.PlaceOrder) and request.action == 'close':
                event['nativeReduceOnly'] = self.capabilities.reduce_only
            if isinstance(request, m.GetIndexPrice):
                event['priceCurrency'] = code.strike_currency
            elif isinstance(
                request,
                (m.GetMarkPrice, m.GetOrderBook, m.GetRecentTrades, m.GetTicker, m.GetCandles),
            ):
                event['priceCurrency'] = code.premium

    @staticmethod
    @abstractmethod
    async def _instrument(symbol: str) -> dm.OptionInstrument: ...


def check_quantity(spec: dm.OptionInstrument, quantity: object, *, market: bool = False) -> None:
    qty = positive(quantity)
    minimum, step, maximum = (
        (spec.market_min, spec.market_step, spec.market_max)
        if market
        else (spec.minimum, spec.step, spec.limit_max)
    )
    if not minimum or not step or not maximum or qty < minimum or qty % step or qty > maximum:
        raise ValueError('Quantity outside native option bounds')


def amended(
    spec: dm.OptionInstrument, leg: Leg, *, quantity: object, filled: object, price: object
) -> None:
    total = positive(quantity)
    done = number(filled)
    premium = positive(price)
    new_qty = positive(leg.quantity) if leg.quantity else total
    new_px = positive(leg.price) if leg.price else premium
    if done >= min(total, new_qty):
        raise ValueError('New option total must exceed cumulative fills')
    if (new_qty, new_px) == (total, premium):
        raise ValueError('Option amendment does not change the order')
    check_quantity(spec, format(new_qty, 'f'))
    check_price(spec, new_px)


class OptionOrders(Orders[dm.WriteRequest | dm.AmendBatchOrders]):
    spec: dm.OptionInstrument
    product = 'option'

    async def check(self) -> Row:
        spec = await type(self).instrument(self.symbol)
        if (
            not isinstance(spec, dm.OptionInstrument)
            or spec.symbol != self.symbol
            or spec.venue != self.venue
            or spec.product != self.product
            or not spec.expires_at
        ):
            raise ValueError('Option product mismatch')
        self.spec = spec
        self.expires_at = spec.expires_at
        req = self.req
        if isinstance(req, (dm.PlaceOrder, dm.PlaceBatchOrders)):
            if (
                req.position_side == 'short'
                and req.action in ('open', 'batch')
                and spec.short_entry is False
            ):
                raise UnsupportedError('Short entries unavailable', capability='short_entry')
            for leg in self.items:
                check_quantity(spec, leg.quantity, market=not leg.price)
                if leg.price:
                    check_price(spec, positive(leg.price))
        if isinstance(req, (dm.AmendOrder, dm.AmendBatchOrders)):
            for leg in self.items:
                if leg.quantity:
                    check_quantity(spec, leg.quantity)
                if leg.price:
                    check_price(spec, positive(leg.price))
        return {'instrument': spec.model_dump(mode='json')}

    def preview(self, terms: Row) -> Row:
        result = super().preview(terms)
        if isinstance(self.req, dm.PlaceOrder):
            result.update(nativeOrder=self.payload(self.req))
        return result

    @abstractmethod
    def payload(self, req: dm.PlaceOrder) -> Row: ...
