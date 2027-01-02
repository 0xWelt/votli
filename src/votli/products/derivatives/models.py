"""Native derivative requests, quantities and execution policies."""

from decimal import Decimal
from typing import ClassVar, Literal

from pydantic import Field

from votli.core import models as m
from votli.core.values import positive


def side(direction: str, *, opening: bool) -> str:
    if direction not in ('long', 'short'):
        raise ValueError('方向不支持')
    return 'buy' if (direction == 'long') == opening else 'sell'


class Instrument(m.Pair):
    product: str = Field(default='usdt_perpetual', exclude_if=lambda v: v == 'usdt_perpetual')
    expires_at: int | None = Field(default=None, exclude_if=lambda v: v is None)
    trading_status: str | None = Field(default=None, exclude_if=lambda v: v is None)
    inverse: bool = Field(default=False, exclude_if=lambda v: not v)
    contract_value_currency: str | None = Field(default=None, exclude_if=lambda v: v is None)
    quote: str = 'USDT'
    settle: str = 'USDT'
    quantity_unit: m.QuantityUnit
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


class OptionInstrument(Instrument):
    product: str = 'option'
    underlying: str
    strike_price: Decimal = Field(gt=0)
    strike_currency: str
    option_type: Literal['call', 'put']
    premium_currency: str
    price_bands: tuple[m.PriceBand, ...] = ()
    minimum_price: Decimal | None = None
    maximum_price: Decimal | None = None
    short_entry: bool | None = None
    public_fee_rates: dict[str, str] | None = Field(default=None, exclude_if=lambda v: v is None)


class GetLongShortRatio(m.Symbol):
    sample: str | None = None
    period: str | None = None
    limit: int = Field(default=20, ge=1)


class GetPositionTiers(m.Symbol):
    margin_mode: Literal['cross', 'isolated'] | None = None


class WatchAlgoOrders(m.Watch, m.Symbol):
    pass


class GetOpenAlgoOrders(m.Recent):
    trigger: bool = False
    trailing: bool = False
    action: ClassVar = 'algos'


class GetAlgoOrderHistory(m.Archive):
    kind = 'algo_orders'


class GetPositionHistory(m.WindowedArchive):
    kind = 'positions'


AlgoType = Literal['tp', 'sl', 'tpsl']


class GetAlgoOrder(m.Symbol):
    algo_type: AlgoType | None = None
    trigger: bool = False
    trailing: bool = False
    action: ClassVar = 'algo-detail'
    algo_id: str | None = None
    algo_client_id: str | None = None


class PositionedWrite(m.Write, m.Symbol):
    position_mode: Literal['hedge', 'one-way'] = 'hedge'

    @property
    def one_way(self) -> bool:
        return self.position_mode == 'one-way'


class ClosePosition(PositionedWrite):
    position_side: Literal['long', 'short']
    margin_mode: Literal['cross', 'isolated', 'native']


class GetPositionMode(m.Request):
    symbol: str | None = None


class SetPositionMode(m.Write):
    symbol: str | None = None
    scope: Literal['symbol', 'product', 'account']
    position_mode: Literal['hedge', 'one-way']


class GetMarginMode(m.Request):
    symbol: str | None = None


class SetMarginMode(m.Write):
    symbol: str | None = None
    scope: Literal['symbol', 'account'] = 'symbol'
    margin_mode: Literal['cross', 'isolated']


class GetLeverageBrackets(m.Symbol):
    """Account-specific leverage limits for one native contract."""


class GetMaxOrderSize(m.Symbol):
    order_price_type: str | None = None
    margin_mode: Literal['cross', 'isolated'] | None = None
    position_side: Literal['long', 'short'] | None = None
    price: m.Amount | None = None
    leverage: m.Amount | None = None

    def validate_terms(self) -> None:
        for value in (self.price, self.leverage):
            if value is not None:
                positive(value)


class GetLeverage(m.Symbol):
    margin_mode: Literal['cross', 'isolated']


class SetLeverage(PositionedWrite):
    margin_mode: Literal['cross', 'isolated']
    leverage: m.Amount
    position_side: Literal['long', 'short', 'both'] = 'both'


class AdjustIsolatedMargin(PositionedWrite):
    position_side: Literal['long', 'short']
    direction: Literal['add', 'reduce']
    amount: m.Amount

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

    def validate_unit(self, native: m.QuantityUnit, *, explicit: bool = False) -> None:
        values = self.values()
        if (
            self.unit is None
            and (native.requires_explicit or explicit)
            and (values or isinstance(self, PlaceBatchOrders))
        ):
            raise ValueError(f'数量须明确指定 --unit {native.value}')
        if self.unit and self.unit != native:
            raise ValueError('不支持数量单位换算')

    def quantities(
        self, native: m.QuantityUnit, *, explicit: bool = False
    ) -> tuple[m.Quantity, ...]:
        self.validate_unit(native, explicit=explicit)
        return tuple(m.Quantity(unit=native, value=positive(v)) for v in self.values())

    def values(self) -> tuple[m.Amount, ...]:
        raise NotImplementedError


class Directional(Sized):
    position_side: Literal['long', 'short']
    margin_mode: Literal['cross', 'isolated', 'native', 'portfolio']


class Single(Directional):
    quantity: m.Amount

    def values(self) -> tuple[m.Amount, ...]:
        return (self.quantity,)


class PlaceTriggerOrder(Single):
    leverage: m.Amount | None = None
    side: Literal['buy', 'sell']
    order_type: Literal['market', 'limit']
    price: m.Amount | None = None
    trigger_type: Literal['last', 'mark']
    trigger_direction: Literal['up', 'down']
    trigger_price: m.Amount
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


SelfTradePrevention = Literal[
    'none',
    'cancel-both',
    'cancel-maker',
    'cancel-taker',
    'expire_taker',
    'expire_maker',
    'expire_both',
]


LimitPriceMatch = Literal[
    'opponent',
    'opponent_5',
    'opponent_10',
    'opponent_20',
    'queue',
    'queue_5',
    'queue_10',
    'queue_20',
]


class PlaceOrder(
    Single, m.Precheck, m.ClientReference, m.LimitPolicy, m.FixedProtection, m.WaitForOrders
):
    protect_full_position: bool = False
    price_match: LimitPriceMatch | None = None
    self_trade_prevention: SelfTradePrevention | None = None
    good_till_date: int | None = Field(
        default=None,
        gt=0,
        description='GTD cancellation time in whole seconds expressed as Unix milliseconds.',
    )
    leverage: m.Amount | None = None
    reduce_only: bool = False
    side: Literal['buy', 'sell']
    order_type: Literal['market', 'limit']
    price: m.Amount | None = None
    tp_pct: tuple[m.Amount, ...] | None = None
    tp_quantities: tuple[m.Amount, ...] | None = None
    sl_pct: m.Amount | None = None
    trigger_type: Literal['last', 'mark'] | None = None

    def validate_order(self) -> None:
        if (self.time_in_force == 'gtd') != (self.good_till_date is not None):
            raise ValueError('GTD and its deadline must be specified together')
        if self.reduce_only and self.action != 'close':
            raise ValueError('Reduce-only requires a closing side')
        if (self.post_only or self.time_in_force) and self.order_type != 'limit':
            raise ValueError('Execution policy requires a limit order')
        if self.price is not None and self.price_match is not None:
            raise ValueError('Use one of price and price-match')
        if (self.order_type == 'limit') != (self.price is not None or self.price_match is not None):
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

    def values(self) -> tuple[m.Amount, ...]:
        return (self.quantity, *(self.tp_quantities or ()))


TrailingBasis = Literal['last', 'mark', 'index', 'native']


PriceMatch = Literal['optimal_5', 'optimal_10', 'optimal_20']


class PlaceTrailingStop(PositionedWrite):
    position_side: Literal['long', 'short']
    margin_mode: Literal['cross', 'isolated', 'native']
    full_position: bool = False
    quantity: m.Amount | None = None
    unit: Literal['contract', 'base'] | None = None
    callback_pct: m.Amount | None = None
    callback_distance: m.Amount | None = None
    activation_price: m.Amount | None = None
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

    def validate_trail(self, native: m.QuantityUnit, *, explicit: bool) -> None:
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


class PlaceLadder(Single, m.LimitPolicy):
    execution: ClassVar[m.Execution] = 'calculated_batch'
    action: ClassVar = 'ladder'
    side: Literal['buy', 'sell']
    start: m.Amount
    end: m.Amount
    count: int
    tp: m.Amount | None = None
    sl: m.Amount | None = None
    lot: m.Amount | None = None


class PlaceBatchOrders(Directional, m.LimitPolicy, m.WaitForOrders):
    execution: ClassVar[m.Execution] = 'native_batch'
    batch: ClassVar[bool] = True
    leverage: m.Amount | None = None
    self_trade_prevention: SelfTradePrevention | None = None
    action: ClassVar = 'batch'
    side: Literal['buy', 'sell']
    order: tuple[tuple[m.Amount, ...], ...]

    def values(self) -> tuple[m.Amount, ...]:
        return tuple(row[1] for row in self.order if len(row) >= 2)


class AmendOrder(Sized):
    action: ClassVar = 'amend'
    order_id: str
    price: m.Amount | None = None
    quantity: m.Amount | None = None

    def values(self) -> tuple[m.Amount, ...]:
        return () if self.quantity is None else (self.quantity,)


class AmendBatchOrders(Sized):
    execution: ClassVar[m.Execution] = 'native_batch'
    action: ClassVar = 'amend-batch'
    order: tuple[tuple[str, m.Amount, m.Amount], ...]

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

    def values(self) -> tuple[m.Amount, ...]:
        return tuple(qty for _, _, qty in self.order if qty != '-')


class CancelOrder(PositionedWrite):
    execution: ClassVar[m.Execution] = 'single_or_batch'
    action: ClassVar = 'cancel'
    order_ids: tuple[str, ...]


class PlaceAlgoOrder(Single, m.FixedProtection):
    source_requires_trigger: ClassVar[bool] = False
    action: ClassVar[str] = 'protect'


class PlaceBatchAlgoOrders(Directional):
    execution: ClassVar[m.Execution] = 'native_batch'
    action: ClassVar = 'batch-algo'
    trigger_type: Literal['last', 'mark'] = 'last'
    order: tuple[tuple[m.Amount, ...], ...]

    def values(self) -> tuple[m.Amount, ...]:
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
    m.GetFundingRate
    | m.GetFundingRateHistory
    | m.GetRecentTrades
    | m.GetOrderBook
    | m.GetCandles
    | m.GetOpenInterest
    | GetPositionTiers
    | GetLongShortRatio
    | m.GetMarkPrice
    | m.GetIndexPrice
)


ReadRequest = (
    m.GetTicker
    | m.GetBalance
    | m.GetPositions
    | m.GetOpenOrders
    | m.GetOrder
    | GetOpenAlgoOrders
    | GetAlgoOrder
    | m.GetFills
    | m.Archive
)


AlgoWrite = PlaceAlgoOrder | CancelAlgoOrder


WriteRequest = PlaceOrder | PlaceLadder | PlaceBatchOrders | AmendOrder | CancelOrder | AlgoWrite
