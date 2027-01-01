"""Shared command contracts. Preserve native decimal spelling until adapter validation."""

from decimal import Decimal
from enum import StrEnum
from typing import Annotated, ClassVar, Literal

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, field_validator
from pydantic.alias_generators import to_snake

from votli.cex.common import side
from votli.core.errors import UnsupportedError
from votli.core.values import positive


class Model(BaseModel):
    model_config = ConfigDict(extra='forbid', frozen=True, strict=True, hide_input_in_errors=True)


class QuantityUnit(StrEnum):
    CONTRACT = 'contract'
    BASE = 'base'

    @property
    def requires_explicit(self) -> bool:
        return self == QuantityUnit.BASE


class Quantity(Model):
    unit: QuantityUnit
    value: Decimal = Field(gt=0, allow_inf_nan=False)


class Product(Model):
    """A native market identifier belongs to one venue and product family."""

    venue: str
    product: str
    symbol: str


class Pair(Product):
    base: str
    quote: str


class Instrument(Pair):
    product: str = Field(default='usdt_perpetual', exclude_if=lambda v: v == 'usdt_perpetual')
    expires_at: int | None = Field(default=None, exclude_if=lambda v: v is None)
    trading_status: str | None = Field(default=None, exclude_if=lambda v: v is None)
    inverse: bool = Field(default=False, exclude_if=lambda v: not v)
    contract_value_currency: str | None = Field(default=None, exclude_if=lambda v: v is None)
    quote: str = 'USDT'
    settle: str = 'USDT'
    quantity_unit: QuantityUnit
    contract_size: Decimal | None
    min_notional: Decimal | None = None
    stop_max: Decimal | None = None
    price_tick: Decimal
    minimum: Decimal
    step: Decimal
    limit_max: Decimal | None
    market_max: Decimal | None
    market_step: Decimal | None
    market_min: Decimal | None


class PriceBand(Model):
    minimum: Decimal = Field(ge=0)
    maximum: Decimal | None
    tick: Decimal = Field(gt=0)


class OptionInstrument(Instrument):
    product: str = 'option'
    underlying: str
    strike_price: Decimal = Field(gt=0)
    strike_currency: str
    option_type: Literal['call', 'put']
    premium_currency: str
    price_bands: tuple[PriceBand, ...] = ()
    minimum_price: Decimal | None = None
    maximum_price: Decimal | None = None
    short_entry: bool | None = None
    public_fee_rates: dict[str, str] | None = Field(default=None, exclude_if=lambda v: v is None)


class Result(Model):
    venue: str
    action: str
    code: int
    events: tuple[dict[str, object], ...]

    @property
    def final(self) -> dict[str, object]:
        return self.events[-1]


class Request(Model):
    """A native operation. Keep business fields identical for Python and Typer."""

    model_config = ConfigDict(revalidate_instances='always')

    @property
    def operation(self) -> str:
        return to_snake(type(self).__name__)


class Symbol(Request):
    symbol: str


class GetInstruments(Request):
    base: str | None = Field(default=None, pattern=r'^[a-zA-Z0-9\u3400-\u9fff]{1,32}$')
    search: str | None = Field(default=None, pattern=r'^[a-zA-Z0-9._\u3400-\u9fff-]{1,64}$')


class GetInstrument(Symbol):
    pass


class GetFundingRate(Symbol):
    pass


class GetFundingRateHistory(Symbol):
    limit: int = Field(default=20, ge=1)


class GetRecentTrades(Symbol):
    limit: int = Field(default=20, ge=1)


class GetOrderBook(Symbol):
    limit: int = Field(default=5, ge=1)


class GetCandles(Symbol):
    interval: str = '1h'
    limit: int = Field(default=100, ge=1)


class GetFeeRates(Symbol):
    pass


class GetOpenInterest(Symbol):
    pass


class GetMarkPrice(Symbol):
    pass


class GetIndexPrice(Symbol):
    pass


class GetTicker(Symbol):
    action: ClassVar = 'ticker'


class GetPermissions(Request):
    pass


class GetBalance(Request):
    asset: str | None = Field(default=None, pattern=r'^[A-Z0-9]{1,32}$')
    action: ClassVar = 'balance'


class GetPositions(Symbol):
    action: ClassVar = 'positions'


class Recent(Symbol):
    limit: int = 20


class GetFills(Recent):
    action: ClassVar = 'fills'


class GetOpenOrders(Recent):
    action: ClassVar = 'pending'
    ordinary_only: bool = False


class GetOpenAlgoOrders(Recent):
    trigger: bool = False
    trailing: bool = False
    action: ClassVar = 'algos'


class Archive(Symbol):
    action: ClassVar = 'history'
    kind: ClassVar[str]
    export_dir: str | None = None


class GetFillHistory(Archive):
    kind = 'fills'


class GetAlgoOrderHistory(Archive):
    kind = 'algo_orders'


class GetOrderHistory(Archive):
    kind = 'orders'


class GetPositionHistory(Archive):
    kind = 'positions'
    start_time: int | None = Field(default=None, ge=1_000_000_000_000, lt=10_000_000_000_000)
    end_time: int | None = Field(default=None, ge=1_000_000_000_000, lt=10_000_000_000_000)

    def window(self) -> tuple[int, int] | None:
        if self.start_time is None and self.end_time is None:
            return None
        if self.start_time is None or self.end_time is None or self.start_time >= self.end_time:
            raise ValueError('Provide increasing start-time and end-time in milliseconds')
        return self.start_time, self.end_time


class GetBills(Archive):
    kind = 'bills'


class GetOrder(Symbol):
    action: ClassVar = 'detail'
    order_id: str | None = None
    client_id: str | None = None


AlgoType = Literal['tp', 'sl', 'tpsl']


class GetAlgoOrder(Symbol):
    algo_type: AlgoType | None = None
    trigger: bool = False
    trailing: bool = False
    action: ClassVar = 'algo-detail'
    algo_id: str | None = None
    algo_client_id: str | None = None


class Write(Request):
    submit: bool = False
    check: bool = False

    @field_validator('quantity', check_fields=False)
    @classmethod
    def positive_quantity(cls, value: str | None) -> str | None:
        """Validate explicit sizes before any native preflight, preserving their spelling."""
        if value is not None:
            positive(value)
        return value


class PositionedWrite(Write, Symbol):
    position_mode: Literal['hedge', 'one-way'] = 'hedge'

    @property
    def one_way(self) -> bool:
        return self.position_mode == 'one-way'


class ClosePosition(PositionedWrite):
    position_side: Literal['long', 'short']
    margin_mode: Literal['cross', 'isolated', 'native']


class GetPositionMode(Request):
    symbol: str | None = None


class SetPositionMode(Write):
    symbol: str | None = None
    scope: Literal['symbol', 'product', 'account']
    position_mode: Literal['hedge', 'one-way']


class GetMarginMode(Request):
    symbol: str | None = None


class SetMarginMode(Write):
    symbol: str | None = None
    scope: Literal['symbol', 'account'] = 'symbol'
    margin_mode: Literal['cross', 'isolated']


def decimal_text(value: object) -> object:
    """Accept exact Python decimals as well as the CLI's original decimal spelling."""
    if not isinstance(value, Decimal):
        return value
    if not value.is_finite() or value.adjusted() >= 18 or int(value.as_tuple().exponent) < -18:
        raise ValueError('Invalid decimal precision')
    return format(value, 'f')


type Amount = Annotated[str | Decimal, BeforeValidator(decimal_text)]


class GetMaxOrderSize(Symbol):
    order_price_type: str | None = None
    margin_mode: Literal['cross', 'isolated'] | None = None
    position_side: Literal['long', 'short'] | None = None
    price: Amount | None = None
    leverage: Amount | None = None

    def validate_terms(self) -> None:
        for value in (self.price, self.leverage):
            if value is not None:
                positive(value)


class GetLeverage(Symbol):
    margin_mode: Literal['cross', 'isolated']


class SetLeverage(PositionedWrite):
    margin_mode: Literal['cross', 'isolated']
    leverage: Amount
    position_side: Literal['long', 'short', 'both'] = 'both'


class AdjustIsolatedMargin(PositionedWrite):
    position_side: Literal['long', 'short']
    direction: Literal['add', 'reduce']
    amount: Amount

    @property
    def delta(self) -> str:
        return ('-' if self.direction == 'reduce' else '') + format(positive(self.amount), 'f')


SettingRequest = (
    AdjustIsolatedMargin
    | GetPositionMode
    | SetPositionMode
    | GetMarginMode
    | SetMarginMode
    | GetLeverage
    | SetLeverage
)


class Sized(PositionedWrite):
    unit: Literal['contract', 'base'] | None = None

    def validate_unit(self, native: QuantityUnit, *, explicit: bool = False) -> None:
        values = self.values()
        if (
            self.unit is None
            and (native.requires_explicit or explicit)
            and (values or isinstance(self, PlaceBatchOrders))
        ):
            raise ValueError(f'数量须明确指定 --unit {native.value}')
        if self.unit and self.unit != native:
            raise ValueError('不支持数量单位换算')

    def quantities(self, native: QuantityUnit, *, explicit: bool = False) -> tuple[Quantity, ...]:
        self.validate_unit(native, explicit=explicit)
        return tuple(Quantity(unit=native, value=positive(v)) for v in self.values())

    def values(self) -> tuple[Amount, ...]:
        raise NotImplementedError


class Directional(Sized):
    position_side: Literal['long', 'short']
    margin_mode: Literal['cross', 'isolated', 'native']


class Single(Directional):
    quantity: Amount

    def values(self) -> tuple[Amount, ...]:
        return (self.quantity,)


TimeInForce = Literal['gtc', 'ioc', 'fok']


class LimitPolicy(Model):
    batch: ClassVar[bool] = False
    post_only: bool = False
    time_in_force: TimeInForce | None = None

    @property
    def tif(self) -> TimeInForce:
        return self.time_in_force or 'gtc'


class PlaceTriggerOrder(Single):
    leverage: Amount | None = None
    side: Literal['buy', 'sell']
    order_type: Literal['market', 'limit']
    price: Amount | None = None
    trigger_type: Literal['last', 'mark']
    trigger_direction: Literal['up', 'down']
    trigger_price: Amount
    validity_hours: int | None = Field(default=None, gt=0)
    reduce_only: bool = False

    @property
    def action(self) -> str:
        return 'open' if self.side == side(self.position_side, opening=True) else 'close'

    def underlying(self) -> PlaceOrder:
        # Reuse validation of the child. This is never an executable fallback.
        return PlaceOrder.model_validate(
            self.model_dump(
                exclude={
                    'trigger_direction',
                    'trigger_price',
                    'trigger_type',
                    'validity_hours',
                    'submit',
                    'check',
                }
            )
        )


class FixedProtection(Model):
    tp: Amount | None = None
    sl: Amount | None = None
    tp_type: Literal['last', 'mark'] | None = None
    sl_type: Literal['last', 'mark'] | None = None
    tp_limit: Amount | None = None
    sl_limit: Amount | None = None

    @property
    def has_limits(self) -> bool:
        return self.tp_limit is not None or self.sl_limit is not None

    @property
    def limit_only(self) -> bool:
        return (
            self.has_limits
            and (self.tp is None or self.tp_limit is not None)
            and (self.sl is None or self.sl_limit is not None)
        )

    def validate_legs(self) -> None:
        for trigger, source, limit in (
            (self.tp, self.tp_type, self.tp_limit),
            (self.sl, self.sl_type, self.sl_limit),
        ):
            if trigger is None and (
                limit is not None or (source is not None and isinstance(self, PlaceOrder))
            ):
                raise ValueError(
                    'An execution price or trigger source requires the corresponding trigger'
                )
            if limit is not None:
                positive(limit)


class PlaceOrder(Single, LimitPolicy, FixedProtection):
    protect_full_position: bool = False
    leverage: Amount | None = None
    reduce_only: bool = False
    side: Literal['buy', 'sell']
    order_type: Literal['market', 'limit']
    price: Amount | None = None
    tp_pct: tuple[Amount, ...] | None = None
    tp_quantities: tuple[Amount, ...] | None = None
    sl_pct: Amount | None = None
    trigger_type: Literal['last', 'mark'] | None = None

    def validate_order(self) -> None:
        if self.reduce_only and self.action != 'close':
            raise ValueError('Reduce-only requires a closing side')
        if (self.post_only or self.time_in_force) and self.order_type != 'limit':
            raise ValueError('Execution policy requires a limit order')
        if (self.order_type == 'limit') != (self.price is not None):
            raise ValueError('Only limit orders require a price')
        protected = any(
            v is not None
            for v in (
                self.tp,
                self.sl,
                self.tp_pct,
                self.tp_quantities,
                self.sl_pct,
                self.trigger_type,
            )
        )
        if self.action == 'close' and protected:
            raise ValueError('Cannot attach protection to a close')

    @property
    def action(self) -> str:
        return 'open' if self.side == side(self.position_side, opening=True) else 'close'

    def values(self) -> tuple[Amount, ...]:
        return (self.quantity, *(self.tp_quantities or ()))


TrailingBasis = Literal['last', 'mark', 'index', 'native']
PriceMatch = Literal['optimal_5', 'optimal_10', 'optimal_20']


class PlaceTrailingStop(PositionedWrite):
    position_side: Literal['long', 'short']
    margin_mode: Literal['cross', 'isolated', 'native']
    full_position: bool = False
    quantity: Amount | None = None
    unit: Literal['contract', 'base'] | None = None
    callback_pct: Amount | None = None
    callback_distance: Amount | None = None
    activation_price: Amount | None = None
    trigger_type: TrailingBasis = 'last'
    price_match: PriceMatch | None = None

    def close(self) -> PlaceOrder:
        if self.quantity is None or self.full_position:
            raise ValueError('A size is required for a fixed-quantity trailing stop')
        return PlaceOrder(
            symbol=self.symbol,
            position_side=self.position_side,
            position_mode=self.position_mode,
            margin_mode=self.margin_mode,
            side='sell' if self.position_side == 'long' else 'buy',
            order_type='market',
            quantity=self.quantity,
            unit=self.unit,
            reduce_only=True,
        )

    def validate_trail(self, native: QuantityUnit, *, explicit: bool) -> None:
        if (self.callback_distance is None) == (self.callback_pct is None):
            raise ValueError('Provide exactly one trailing callback')
        if self.full_position:
            if self.quantity is not None or self.unit is not None:
                raise ValueError('A position-wide trailing stop cannot carry a quantity or unit')
        else:
            self.close().quantities(native, explicit=explicit)
        for value in (self.activation_price, self.callback_pct, self.callback_distance):
            if value is not None:
                positive(value)


class PlaceLadder(Single, LimitPolicy):
    action: ClassVar = 'ladder'
    side: Literal['buy', 'sell']
    start: Amount
    end: Amount
    count: int
    tp: Amount | None = None
    sl: Amount | None = None
    lot: Amount | None = None


SelfTradePrevention = Literal['none', 'cancel-both', 'cancel-maker', 'cancel-taker']


class PlaceBatchOrders(Directional, LimitPolicy):
    batch: ClassVar[bool] = True
    leverage: Amount | None = None
    self_trade_prevention: SelfTradePrevention | None = None
    action: ClassVar = 'batch'
    side: Literal['buy', 'sell']
    order: tuple[tuple[Amount, ...], ...]

    def values(self) -> tuple[Amount, ...]:
        return tuple(row[1] for row in self.order if len(row) >= 2)


class AmendOrder(Sized):
    action: ClassVar = 'amend'
    order_id: str
    price: Amount | None = None
    quantity: Amount | None = None

    def values(self) -> tuple[Amount, ...]:
        return () if self.quantity is None else (self.quantity,)


class AmendBatchOrders(Sized):
    action: ClassVar = 'amend-batch'
    order: tuple[tuple[str, Amount, Amount], ...]

    def changes(self) -> tuple[AmendOrder, ...]:
        rows = []
        seen: set[str] = set()
        for oid, price, qty in self.order:
            if oid in seen or (price == '-' and qty == '-'):
                raise ValueError(
                    'Each amendment needs a distinct order ID and a price or new total'
                )
            seen.add(oid)
            if price != '-':
                positive(price)
            if qty != '-':
                positive(qty)
            rows.append(
                AmendOrder(
                    symbol=self.symbol,
                    order_id=oid,
                    price=None if price == '-' else price,
                    quantity=None if qty == '-' else qty,
                    position_mode=self.position_mode,
                    unit=self.unit,
                )
            )
        if len(rows) < 2:
            raise ValueError('Provide at least two amendments')
        return tuple(rows)

    def values(self) -> tuple[Amount, ...]:
        return tuple(qty for _, _, qty in self.order if qty != '-')


CancelKind = Literal['ordinary', 'algo', 'trigger', 'tp-sl', 'all']


class CancelAllOrders(Write, Symbol):
    order_kind: CancelKind


class CancelOrder(PositionedWrite):
    action: ClassVar = 'cancel'
    order_ids: tuple[str, ...]


class PlaceAlgoOrder(Single, FixedProtection):
    action: ClassVar[str] = 'protect'


class PlaceBatchAlgoOrders(Directional):
    action: ClassVar = 'batch-algo'
    trigger_type: Literal['last', 'mark'] = 'last'
    order: tuple[tuple[Amount, ...], ...]

    def values(self) -> tuple[Amount, ...]:
        return tuple(row[2] for row in self.order if len(row) >= 3)

    def stops(self) -> tuple[PlaceAlgoOrder, ...]:
        if len(self.order) < 2:
            raise ValueError('Specify at least two independent stops')
        result = []
        for row in self.order:
            if len(row) not in (3, 4) or row[0] not in ('tp', 'sl'):
                raise ValueError('Expected tp|sl TRIGGER QUANTITY [LIMIT]')
            tp = row[0] == 'tp'
            limit = row[3] if len(row) == 4 else None
            positive(row[1])
            positive(row[2])
            item = PlaceAlgoOrder(
                symbol=self.symbol,
                position_mode=self.position_mode,
                position_side=self.position_side,
                margin_mode=self.margin_mode,
                quantity=row[2],
                unit=self.unit,
                tp=row[1] if tp else None,
                sl=None if tp else row[1],
                tp_limit=limit if tp else None,
                sl_limit=None if tp else limit,
                tp_type=self.trigger_type if tp else None,
                sl_type=None if tp else self.trigger_type,
            )
            item.validate_legs()
            result.append(item)
        return tuple(result)


class AmendAlgoOrder(PlaceAlgoOrder):
    action: ClassVar[str] = 'amend-algo'
    algo_id: str


class CancelAlgoOrder(PositionedWrite):
    algo_type: AlgoType | None = None
    trigger: bool = False
    trailing: bool = False
    action: ClassVar = 'cancel-algo'
    algo_id: str


MarketRead = (
    GetFundingRate
    | GetFundingRateHistory
    | GetRecentTrades
    | GetOrderBook
    | GetCandles
    | GetOpenInterest
    | GetMarkPrice
    | GetIndexPrice
)

ReadRequest = (
    GetTicker
    | GetBalance
    | GetPositions
    | GetOpenOrders
    | GetOrder
    | GetOpenAlgoOrders
    | GetAlgoOrder
    | GetFills
    | Archive
)
AlgoWrite = PlaceAlgoOrder | CancelAlgoOrder
WriteRequest = PlaceOrder | PlaceLadder | PlaceBatchOrders | AmendOrder | CancelOrder | AlgoWrite


def _need(enabled: bool, feature: str) -> None:
    if not enabled:
        raise UnsupportedError(feature, capability=feature)


class Features(Model):
    """An operation is unavailable unless its exact request type is enabled."""

    operations: frozenset[type[Request]] = Field(default_factory=frozenset, exclude=True)
    public_reads: frozenset[type[Request]] | None = Field(default=None, exclude=True)

    def describe(self) -> dict[str, object]:
        return self.model_dump(mode='json')

    def supports(self, model: type[Request]) -> bool:
        return model in self.operations

    def require(self, model: type[Request]) -> None:
        if not self.supports(model):
            feature = to_snake(model.__name__)
            raise UnsupportedError(feature, capability=feature)

    def visible(self, model: type[Request], _field: str, /) -> bool:
        return self.supports(model)

    def public(self, module: str, model: type[Request] | None) -> bool:
        if model is not None and issubclass(model, Write):
            return False
        if self.public_reads is None:
            return module == 'market'
        return model is not None and model in self.public_reads


class OrderFeatures(Features):
    """Order book and execution policies shared by cash and derivative products."""

    order_client_lookup: bool = True
    recent_trades_limit: int = Field(default=0, ge=0)
    book_limit: int = Field(default=0, ge=0)
    book_depths: tuple[int, ...] = ()
    candle_intervals: tuple[str, ...] = ()
    candle_limit: int = Field(default=0, ge=0)
    market_order: bool = False
    limit_order: bool = False
    time_in_force: tuple[TimeInForce, ...] = ()
    post_only: bool = False
    attached_protection: bool = False
    attached_trigger_types: tuple[Literal['last', 'mark'], ...] = ()
    attached_limit_protection: bool = False
    attached_limit_required: bool = False
    batch_protection: bool = False
    oco: bool = False
    partial_amend: bool = False
    algo_client_lookup: bool = False
    amend_replaces_order: bool = False
    amend_batch_limit: int = Field(default=0, ge=0)
    # Zero disables a batch. None means the endpoint has no published maximum.
    batch_limit: int | None = Field(default=0, ge=0)
    batch_time_in_force: tuple[TimeInForce, ...] = Field(
        default_factory=lambda data: data['time_in_force'] if data['batch_limit'] != 0 else ()
    )
    cancel_all_limit: int | None = Field(default=None, gt=0)
    cancel_all_kinds: tuple[CancelKind, ...] = ()
    cancel_limit: int | None = Field(default=0, ge=0)

    def required(self, _model: type[Request], _name: str, /) -> bool:
        return False

    def visible(self, model: type[Request], name: str) -> bool:
        if not self.supports(model):
            return False
        if model is GetOrder and name == 'client_id':
            return self.order_client_lookup
        if name == 'algo_client_id':
            return self.algo_client_lookup
        return True

    def attachment_field(self, name: str) -> bool:
        if name in ('tp_type', 'sl_type'):
            return bool(self.attached_trigger_types)
        if name in ('tp_limit', 'sl_limit'):
            return self.attached_limit_protection
        return name not in ('tp', 'sl') or self.attached_protection

    def choices(self, model: type[Request], name: str) -> tuple[object, ...]:
        """Native choices for a single field. Validate the combination at execution."""
        if model is CancelAllOrders and name == 'order_kind':
            return self.cancel_all_kinds
        if issubclass(model, LimitPolicy) and name == 'time_in_force':
            return self.batch_time_in_force if model.batch else self.time_in_force
        if name == 'order_type':
            return tuple(
                k
                for k, enabled in [('market', self.market_order), ('limit', self.limit_order)]
                if enabled
            )
        if name in ('tp_type', 'sl_type'):
            return self.attached_trigger_types
        return ()

    def check(self, request: Request) -> None:
        self.require(type(request))
        if isinstance(request, GetOrder) and request.client_id is not None:
            _need(self.order_client_lookup, 'order_client_lookup')
        elif isinstance(request, GetRecentTrades):
            _need(request.limit <= self.recent_trades_limit, 'recent_trades_limit')
        elif isinstance(request, GetOrderBook):
            _need(request.limit <= self.book_limit, 'book_limit')
            _need(not self.book_depths or request.limit in self.book_depths, 'book_depths')
        elif isinstance(request, GetCandles):
            _need(request.interval in self.candle_intervals, 'candle_interval')
            _need(request.limit <= self.candle_limit, 'candle_limit')
        elif isinstance(request, CancelAllOrders):
            _need(request.order_kind in self.cancel_all_kinds, 'cancel_all_kinds')
        elif isinstance(request, LimitPolicy):
            if request.post_only:
                _need(self.post_only, 'post_only')
            if request.time_in_force is not None:
                choices = self.batch_time_in_force if request.batch else self.time_in_force
                _need(request.time_in_force in choices, 'time_in_force')


class DerivativeCapabilities(OrderFeatures):
    """Contract, margin, position and settlement policies."""

    native_unit: QuantityUnit
    explicit_unit: bool = Field(default=False, exclude=True)
    order_margin_modes: tuple[str, ...] = ('cross', 'isolated')
    balance_asset_required: bool = False
    catalog_base_required: bool = False
    entry_leverage_required: bool = False
    leverage_write_modes: tuple[Literal['cross', 'isolated'], ...] = Field(
        default_factory=lambda data: (
            ('cross', 'isolated') if SetLeverage in data['operations'] else ()
        )
    )
    max_size_scope: (
        Literal['margin_mode', 'position_side', 'price_leverage', 'order_price_type'] | None
    ) = None
    max_size_price_types: tuple[str, ...] = ()
    position_mode_scope: Literal['symbol', 'product', 'account'] | None = None
    position_mode_reference: bool = False
    margin_mode_scope: Literal['symbol', 'account', 'order'] | None = None
    position_history_kind: (
        Literal['updates', 'closed_pnl', 'position_history', 'position_close'] | None
    ) = None
    funding_history_limit: int = Field(default=0, ge=0)
    position_modes: tuple[Literal['hedge', 'one-way'], ...] = ()
    isolated_hedge_leverage: Literal['shared', 'per-side', 'both-or-side'] | None = None
    trailing_scope: Literal['quantity', 'position'] | None = None
    trailing_callbacks: tuple[Literal['pct', 'distance'], ...] = ()
    trailing_trigger_types: tuple[TrailingBasis, ...] = ()
    trailing_price_matches: tuple[PriceMatch, ...] = ()
    trailing_filter: bool = False
    trailing_activation_required: bool = False
    trigger_filter: bool = False
    trigger_validity_hours: tuple[int, ...] = ()
    trigger_direction: Literal['explicit', 'inferred'] | None = None
    trigger_order_types: tuple[Literal['market', 'limit'], ...] = Field(
        default_factory=lambda data: tuple(
            t
            for t in ('market', 'limit')
            if data.get('trigger_direction') and data.get(t + '_order')
        )
    )
    trigger_price_types: tuple[Literal['last', 'mark'], ...] = Field(
        default_factory=lambda data: ('last', 'mark') if data.get('trigger_direction') else ()
    )
    trigger_close_modes: tuple[Literal['hedge', 'one-way'], ...] = Field(
        default_factory=lambda data: (
            data.get('position_modes', ()) if data.get('trigger_direction') else ()
        )
    )
    reduce_only: bool = False
    hedge_reduce_only_via: Literal['position-side', 'trade-side', 'flag'] | None = None
    attached_full_position: bool = False
    attached_market_only: bool = False
    attached_default_trigger: Literal['last', 'mark'] | None = None
    shared_attached_trigger: bool = False
    position_limit_required: bool = False
    position_trigger_types: tuple[Literal['last', 'mark'], ...] = Field(
        default_factory=lambda data: (
            ('last', 'mark') if PlaceAlgoOrder in data.get('operations', ()) else ()
        )
    )
    position_limit_protection: bool = False
    paired_protection: Literal['oco', 'partial'] | None = None
    dynamic_protection: bool = False
    split_take_profit: bool = False
    amend_oco: bool = False
    amend_unfilled_only: bool = False
    algo_lookup_types: tuple[AlgoType, ...] = ()
    algo_batch_limit: int = Field(default=0, ge=0)
    batch_stp_modes: tuple[SelfTradePrevention, ...] = ()
    batch_account: Literal['market-maker'] | None = None
    close_position_method: (
        Literal['close-position', 'zero-quantity', 'auto-size', 'flash-close', 'close-order'] | None
    ) = None

    def describe(self) -> dict[str, object]:
        fields = super().describe()
        fields['unit_required_for_quantity'] = (
            self.explicit_unit or self.native_unit.requires_explicit
        )
        default = PositionedWrite.model_fields['position_mode'].default
        if default in self.position_modes and self.supports(PlaceOrder):
            fields['default_position_mode'] = default
        return fields

    def visible(self, model: type[Request], name: str) -> bool:
        if not super().visible(model, name):
            return False
        flags: dict[tuple[type[Request], str], bool] = {
            (PlaceTriggerOrder, 'leverage'): self.entry_leverage_required,
            (PlaceBatchOrders, 'leverage'): self.entry_leverage_required,
            (PlaceTriggerOrder, 'validity_hours'): bool(self.trigger_validity_hours),
            (GetAlgoOrder, 'algo_type'): bool(self.algo_lookup_types),
            (CancelAlgoOrder, 'algo_type'): bool(self.algo_lookup_types),
            (GetBalance, 'asset'): self.balance_asset_required,
            (PlaceBatchOrders, 'self_trade_prevention'): bool(self.batch_stp_modes),
            (PlaceOrder, 'reduce_only'): self.reduce_only,
            (PlaceOrder, 'protect_full_position'): self.attached_full_position,
        }
        if (model, name) in flags:
            return flags[model, name]
        if model is PlaceTrailingStop:
            return {
                'full_position': self.trailing_scope == 'position',
                'quantity': self.trailing_scope == 'quantity',
                'unit': self.trailing_scope == 'quantity',
                'callback_pct': 'pct' in self.trailing_callbacks,
                'callback_distance': 'distance' in self.trailing_callbacks,
                'trigger_type': len(self.trailing_trigger_types) > 1
                or 'native' in self.trailing_trigger_types,
                'price_match': bool(self.trailing_price_matches),
            }.get(name, True)
        if model is GetMaxOrderSize:
            return (
                name in ('symbol', self.max_size_scope)
                or (name == 'price' and self.max_size_scope != 'order_price_type')
                or (name == 'leverage' and self.max_size_scope in ('margin_mode', 'price_leverage'))
            )
        if name == 'trigger' and model in (GetOpenAlgoOrders, GetAlgoOrder):
            return self.trigger_filter
        return self._protection_field(model, name)

    def _protection_field(self, model: type[Request], name: str) -> bool:
        if name == 'trailing':
            return self.trailing_filter
        if model is PlaceOrder:
            return {
                'leverage': self.entry_leverage_required,
                'tp_pct': self.dynamic_protection,
                'sl_pct': self.dynamic_protection,
                'trigger_type': self.dynamic_protection,
                'tp_quantities': self.split_take_profit,
            }.get(name, self.attachment_field(name))
        if name in ('tp_limit', 'sl_limit'):
            return model is PlaceAlgoOrder and self.position_limit_protection
        return True

    def leverage_sides(self) -> tuple[str, ...]:
        if self.leverage_write_modes == ('cross',) or self.isolated_hedge_leverage == 'shared':
            return ('both',)
        return ('long', 'short', 'both')

    def choices(self, model: type[Request], name: str) -> tuple[object, ...]:
        if name == 'algo_type':
            return self.algo_lookup_types
        if name in ('tp_type', 'sl_type') and issubclass(model, PlaceAlgoOrder):
            return self.position_trigger_types
        if name == 'position_mode' and issubclass(model, PositionedWrite):
            return self.position_modes
        if name == 'margin_mode' and issubclass(
            model, (Directional, ClosePosition, PlaceTrailingStop)
        ):
            return self.order_margin_modes
        return {
            (PlaceBatchAlgoOrders, 'trigger_type'): self.position_trigger_types,
            (PlaceBatchOrders, 'self_trade_prevention'): self.batch_stp_modes,
            (SetLeverage, 'margin_mode'): self.leverage_write_modes,
            (SetLeverage, 'position_side'): self.leverage_sides(),
            (PlaceTriggerOrder, 'order_type'): self.trigger_order_types,
            (PlaceTriggerOrder, 'trigger_type'): self.trigger_price_types,
            (PlaceTriggerOrder, 'validity_hours'): self.trigger_validity_hours,
            (PlaceTrailingStop, 'price_match'): self.trailing_price_matches,
            (PlaceTrailingStop, 'trigger_type'): self.trailing_trigger_types,
        }.get((model, name), super().choices(model, name))

    def required(self, model: type[Request], name: str) -> bool:
        return (
            (name == 'order_price_type' and self.max_size_scope == name)
            or (name == 'self_trade_prevention' and bool(self.batch_stp_modes))
            or (
                model is PlaceBatchOrders
                and name == 'leverage'
                and self.entry_leverage_required
                and self.supports(model)
            )
            or (
                name == 'validity_hours'
                and bool(self.trigger_validity_hours)
                and self.supports(model)
            )
            or (
                model is PlaceTrailingStop
                and (
                    (name == 'price_match' and bool(self.trailing_price_matches))
                    or (name == 'trigger_type' and self.trailing_trigger_types == ('native',))
                )
            )
        )

    def _check_scope(self, request: Request) -> None:
        if isinstance(request, (Directional, PlaceTrailingStop, ClosePosition)):
            _need(request.margin_mode in self.order_margin_modes, 'margin_mode')
        if isinstance(request, GetInstruments) and self.catalog_base_required and not request.base:
            raise ValueError('Select a base asset for the option chain')
        if isinstance(request, GetBalance):
            if self.balance_asset_required and request.asset is None:
                raise ValueError('Select the native settlement asset')
            if not self.balance_asset_required and request.asset is not None:
                _need(False, 'balance_asset')
        if isinstance(request, (GetOpenAlgoOrders, GetAlgoOrder, CancelAlgoOrder)):
            self._check_algo_filter(request)

    def check(self, request: Request) -> None:
        super().check(request)
        self._check_scope(request)
        if isinstance(request, PlaceTriggerOrder):
            self._check_trigger(request)
        elif isinstance(request, PlaceTrailingStop):
            self._check_trailing(request)
        elif isinstance(request, LimitPolicy):
            self._check_policy(request)
        elif isinstance(request, GetMaxOrderSize):
            self._check_size_query(request)
        elif isinstance(request, SetLeverage):
            self._check_leverage(request)
        elif isinstance(request, GetFundingRateHistory):
            _need(request.limit <= self.funding_history_limit, 'funding_history_limit')
        elif isinstance(request, (AmendBatchOrders, AmendOrder)):
            self._check_amend(request)
        elif isinstance(request, CancelOrder):
            _need(
                self.cancel_limit is None or len(request.order_ids) <= self.cancel_limit,
                'cancel_limit',
            )
        elif isinstance(request, (PlaceAlgoOrder, PlaceBatchAlgoOrders)):
            self._check_stops(request)
        elif isinstance(request, GetAlgoOrder) and request.algo_client_id is not None:
            _need(self.algo_client_lookup, 'algo_client_lookup')

    def _check_amend(self, req: AmendBatchOrders | AmendOrder) -> None:
        if isinstance(req, AmendOrder):
            if (req.price is None) != (req.quantity is None):
                _need(self.partial_amend, 'partial_amend')
            return
        _need(len(req.order) <= self.amend_batch_limit, 'amend_batch_limit')
        for change in req.changes():
            self.check(change)

    def _check_trigger(self, request: PlaceTriggerOrder) -> None:
        _need(self.trigger_direction is not None, 'trigger_direction')
        _need(request.order_type in self.trigger_order_types, 'trigger_order_types')
        _need(request.trigger_type in self.trigger_price_types, 'trigger_price_types')
        if request.action == 'close':
            _need(request.position_mode in self.trigger_close_modes, 'trigger_close_modes')
        if self.trigger_validity_hours and request.validity_hours is None:
            raise ValueError('Select a native trigger validity in hours')
        if request.validity_hours is not None:
            _need(request.validity_hours in self.trigger_validity_hours, 'trigger_validity_hours')
        self._check_order(request.underlying())

    def _check_algo_filter(self, req: GetOpenAlgoOrders | GetAlgoOrder | CancelAlgoOrder) -> None:
        kind = None if isinstance(req, GetOpenAlgoOrders) else req.algo_type
        if sum((req.trigger, req.trailing, kind is not None)) > 1:
            raise ValueError('Specify only one algo kind')
        if kind is not None:
            _need(kind in self.algo_lookup_types, 'algo_lookup_types')
        elif self.algo_lookup_types and not (
            req.trigger or req.trailing or isinstance(req, GetOpenAlgoOrders)
        ):
            raise ValueError('Specify --algo-type, --trigger or --trailing')
        if req.trailing:
            _need(self.trailing_filter, 'trailing_filter')
        if req.trigger and not isinstance(req, CancelAlgoOrder):
            _need(self.trigger_filter, 'trigger_filter')

    def _check_trailing(self, req: PlaceTrailingStop) -> None:
        _need(
            self.trailing_scope == ('position' if req.full_position else 'quantity'),
            'trailing_scope',
        )
        kind = 'pct' if req.callback_pct is not None else 'distance'
        _need(kind in self.trailing_callbacks, 'trailing_callbacks')
        _need(req.trigger_type in self.trailing_trigger_types, 'trailing_trigger_types')
        if self.trailing_price_matches and req.price_match is None:
            raise ValueError('Select an explicit trailing execution price match')
        if req.price_match is not None:
            _need(req.price_match in self.trailing_price_matches, 'trailing_price_matches')
        req.validate_trail(self.native_unit, explicit=self.explicit_unit)
        if self.trailing_activation_required and req.activation_price is None:
            raise ValueError('An activation price is required')

    def _check_size_query(self, request: GetMaxOrderSize) -> None:
        if self.max_size_scope == 'order_price_type':
            if request.order_price_type is None:
                raise ValueError('Specify a native order price type')
            _need(request.order_price_type in self.max_size_price_types, 'max_size_price_types')
            _need(
                all(
                    v is None
                    for v in (
                        request.margin_mode,
                        request.position_side,
                        request.price,
                        request.leverage,
                    )
                ),
                'max_size_scope',
            )
            return
        _need(request.order_price_type is None, 'max_size_scope')
        if self.max_size_scope == 'price_leverage':
            _need(request.position_side is None and request.margin_mode is None, 'max_size_scope')
            if request.price is None or request.leverage is None:
                raise ValueError('Provide a price and leverage')
            return
        if self.max_size_scope == 'margin_mode':
            _need(request.position_side is None, 'max_size_scope')
            if request.margin_mode is None:
                raise ValueError('Specify margin mode for this venue')
        else:
            _need(
                self.max_size_scope == 'position_side'
                and request.margin_mode is None
                and request.leverage is None,
                'max_size_scope',
            )
            if request.position_side is None:
                raise ValueError('Specify position side for this venue')

    def _check_stops(self, req: PlaceAlgoOrder | PlaceBatchAlgoOrders) -> None:
        if isinstance(req, PlaceBatchAlgoOrders):
            _need(len(req.order) <= self.algo_batch_limit, 'algo_batch_limit')
            for stop in req.stops():
                self._check_protection(stop)
        else:
            self._check_protection(req)

    def _check_protection(self, request: PlaceAlgoOrder) -> None:
        _need(not self.position_limit_required or request.limit_only, 'position_limit_required')
        for source in (request.tp_type, request.sl_type):
            if source:
                _need(source in self.position_trigger_types, 'position_trigger_types')
        if request.tp is not None and request.sl is not None:
            _need(self.oco, 'oco')
            if isinstance(request, AmendAlgoOrder):
                _need(self.amend_oco, 'amend_oco')
        if request.has_limits:
            _need(
                self.position_limit_protection and not isinstance(request, AmendAlgoOrder),
                'position_limit_protection',
            )

    def _check_policy(self, request: LimitPolicy) -> None:
        if isinstance(request, PlaceOrder):
            self._check_order(request)
        elif isinstance(request, PlaceBatchOrders):
            self._entry_leverage(request)
            _need(self.batch_limit is None or len(request.order) <= self.batch_limit, 'batch_limit')
            if self.batch_stp_modes and request.self_trade_prevention is None:
                raise ValueError('Choose the native self-trade prevention mode')
            if request.self_trade_prevention is not None:
                _need(request.self_trade_prevention in self.batch_stp_modes, 'batch_stp_modes')
            if any(len(row) > 2 for row in request.order):
                _need(self.batch_protection, 'batch_protection')

    def _check_leverage(self, request: SetLeverage) -> None:
        _need(request.margin_mode in self.leverage_write_modes, 'leverage_write_modes')
        by_side = request.margin_mode == 'isolated' and not request.one_way
        if request.position_side != 'both':
            _need(
                by_side and self.isolated_hedge_leverage in ('per-side', 'both-or-side'),
                'side_leverage',
            )
        elif by_side:
            _need(self.isolated_hedge_leverage in ('shared', 'both-or-side'), 'shared_leverage')

    def _entry_leverage(self, request: PlaceOrder | PlaceBatchOrders) -> None:
        if self.entry_leverage_required and request.action in ('open', 'batch'):
            if request.leverage is None or positive(request.leverage) % 1:
                raise ValueError('Opening this contract requires an explicit whole leverage')
        elif request.leverage is not None:
            _need(False, 'entry_leverage')

    def _check_attachment(self, request: PlaceOrder) -> None:
        _need(self.attached_protection, 'attached_protection')
        _need(
            request.protect_full_position == self.attached_full_position, 'attached_full_position'
        )
        _need(
            not self.attached_market_only or request.order_type == 'market', 'attached_market_only'
        )
        if self.shared_attached_trigger and request.tp and request.sl:
            _need(
                (request.tp_type or 'last') == (request.sl_type or 'last'),
                'shared_attached_trigger',
            )
        for source in (request.tp_type, request.sl_type):
            if source:
                _need(source in self.attached_trigger_types, 'attached_trigger_types')
        _need(not self.attached_limit_required or request.limit_only, 'attached_limit_required')
        _need(not request.has_limits or self.attached_limit_protection, 'attached_limit_protection')

    def _check_order(self, request: PlaceOrder) -> None:
        self._entry_leverage(request)
        if request.reduce_only:
            _need(
                self.reduce_only and (request.one_way or self.hedge_reduce_only_via is not None),
                'reduce_only',
            )
        if request.order_type == 'market':
            _need(self.market_order, 'market_order')
        else:
            _need(self.limit_order, 'limit_order')
        if request.protect_full_position:
            _need(self.attached_full_position, 'attached_full_position')
            if request.tp is None and request.sl is None:
                raise ValueError('Whole-position protection requires a TP or SL')
        if request.tp is not None or request.sl is not None:
            self._check_attachment(request)
        if any(
            v is not None
            for v in (
                request.tp_pct,
                request.sl_pct,
                request.tp_quantities,
                request.trigger_type,
            )
        ):
            _need(self.dynamic_protection, 'dynamic_protection')
        if len(request.tp_pct or ()) > 1 or request.tp_quantities is not None:
            _need(self.split_take_profit, 'split_take_profit')
