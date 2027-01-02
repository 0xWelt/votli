"""Cash spot contracts. Units are explicit even when the native venue has a default."""

import re
from decimal import Decimal
from typing import ClassVar, Literal, NamedTuple

from pydantic import Field

from votli.core import models as m
from votli.core.errors import UnsupportedError
from votli.core.rest import text
from votli.core.values import positive
from votli.products.strategies import StrategyFeatures


Unit = Literal['base', 'quote']


class GetBalance(m.Request):
    asset: m.AssetFilter | None = None


class WatchBalance(m.Watch):
    asset: m.AssetFilter


class GetBills(m.Request):
    asset: str = Field(pattern=r'^[A-Za-z0-9\u3400-\u9fff]{1,32}$')
    export_dir: str | None = None


class GetOpenOrders(m.Recent):
    pass


class GetOpenAlgoOrders(m.Recent):
    algo_type: str


class GetAlgoOrderHistory(m.Archive):
    kind = 'algo_orders'
    from_id: str | None = None
    start_time: int | None = None
    end_time: int | None = None
    limit: int = Field(default=500, ge=1, le=1000)


class GetAlgoOrder(m.Symbol):
    algo_type: str
    algo_id: str | None = None
    algo_client_id: str | None = None


class CancelAlgoOrder(m.Symbol, m.Write):
    algo_type: str
    algo_id: str


type AlgoQuery = GetOpenAlgoOrders | GetAlgoOrder


class CancelOrder(m.Symbol, m.Write):
    execution: ClassVar[m.Execution] = 'single_or_batch'
    order_ids: tuple[str, ...]


class AmendOrder(m.Symbol, m.Write, m.Precheck):
    precheck_feature = 'amend_precheck'
    order_id: str
    price: m.Amount | None = None
    quantity: m.Amount | None = None
    unit: Literal['base'] | None = None

    def validate_change(self) -> None:
        if self.quantity is None and self.price is None:
            raise ValueError('Specify the new limit price or total size')
        if self.quantity is not None:
            positive(self.quantity)
            if self.unit != 'base':
                raise ValueError('Spot amendments require --unit base for the total quantity')
        if self.price is not None:
            positive(self.price)


def check_levels(high: object, low: object, reference: object) -> None:
    upper = positive(high) if high is not None else None
    lower = positive(low) if low is not None else None
    ref = positive(reference) if reference is not None else None
    if (upper and lower and lower >= upper) or (
        ref and ((upper and upper <= ref) or (lower and lower >= ref))
    ):
        raise ValueError('Cash exit triggers conflict with the order side or reference price')


class PlaceOrder(
    m.Symbol, m.Write, m.Precheck, m.ClientReference, m.LimitPolicy, m.FixedProtection
):
    side: Literal['buy', 'sell']
    order_type: Literal['market', 'limit']
    quantity: m.Amount
    unit: Unit
    display_quantity: m.Amount | None = Field(
        default=None,
        description='Visible base amount of a native iceberg. Quantity remains the total.',
    )
    price: m.Amount | None = None
    bracket: tuple[m.Amount, m.Amount] | None = None

    @property
    def attached(self) -> bool:
        return self.tp is not None or self.sl is not None or self.bracket is not None

    def check_triggers(self, reference: object) -> None:
        high, low = self.bracket or (
            (self.tp, self.sl) if self.side == 'buy' else (self.sl, self.tp)
        )
        check_levels(high, low, reference)

    def validate_order(self) -> None:
        positive(self.quantity)
        self.validate_legs()
        if self.bracket and (self.tp is not None or self.sl is not None):
            raise ValueError('Choose a native bracket or explicit trigger legs')
        self.check_triggers(self.price)
        if self.display_quantity is not None and (
            self.order_type != 'limit'
            or self.unit != 'base'
            or positive(self.display_quantity) >= positive(self.quantity)
        ):
            raise ValueError('Visible size must be below the total of a base limit')
        if self.order_type == 'market':
            if self.price is not None or self.post_only or self.time_in_force is not None:
                raise ValueError('Market orders take no limit price or limit policy')
        else:
            positive(self.price)
            if self.post_only and self.time_in_force is not None:
                raise ValueError('Choose post-only or time in force')


class ExitLeg(NamedTuple):
    kind: Literal['tp', 'sl']
    trigger: m.Amount
    limit: m.Amount | None
    above: bool


class PlaceAlgoOrder(m.Symbol, m.Write, m.FixedProtection):
    """The side is the actual cash trade, independent of earlier fills."""

    side: Literal['buy', 'sell']
    quantity: m.Amount
    unit: Literal['base']

    bracket: tuple[m.Amount, m.Amount] | tuple[m.Amount, m.Amount, m.Amount] | None = None

    def legs(self) -> tuple[ExitLeg, ...]:
        result: list[ExitLeg] = []
        if self.tp is not None:
            result.append(ExitLeg('tp', self.tp, self.tp_limit, self.side == 'sell'))
        if self.sl is not None:
            result.append(ExitLeg('sl', self.sl, self.sl_limit, self.side == 'buy'))
        return tuple(result)

    def validate_order(self) -> None:
        positive(self.quantity)
        self.validate_legs()
        if self.bracket and self.legs():
            raise ValueError('Choose a resting bracket or explicit trigger legs')
        if not self.bracket and not self.legs():
            raise ValueError('Specify a cash take-profit or stop-loss')
        if self.bracket and len(self.bracket) == 3:
            positive(self.bracket[2])
        self.check_triggers(None)

    def check_triggers(self, reference: object) -> None:
        profit, loss = self.bracket[:2] if self.bracket else (self.tp, self.sl)
        high, low = (profit, loss) if self.side == 'sell' else (loss, profit)
        check_levels(high, low, reference)


class PlaceBatchOrders(m.Symbol, m.Write, m.LimitPolicy):
    execution: ClassVar[m.Execution] = 'native_batch'
    batch: ClassVar[bool] = True
    side: Literal['buy', 'sell']
    order: tuple[tuple[m.Amount, ...], ...] = Field(min_length=2)
    unit: Literal['base']

    def rows(self) -> tuple[PlaceOrder, ...]:
        result: list[PlaceOrder] = []
        for values in self.order:
            if len(values) not in (2, 4, 6):
                raise ValueError('Expected PRICE QUANTITY [TP SL [TP_LIMIT SL_LIMIT]]')
            prices = [value if value != '-' else None for value in values[2:]]
            if prices and not any(prices[:2]):
                raise ValueError('An exit row needs at least one trigger')
            if len(prices) == 4 and not any(prices[2:]):
                raise ValueError('Specify a limit or omit both execution columns')
            tp, sl, tp_limit, sl_limit = prices + [None] * (4 - len(prices))
            result.append(
                PlaceOrder(
                    symbol=self.symbol,
                    side=self.side,
                    order_type='limit',
                    price=values[0],
                    quantity=values[1],
                    unit=self.unit,
                    post_only=self.post_only,
                    time_in_force=self.time_in_force,
                    tp=tp,
                    sl=sl,
                    tp_limit=tp_limit,
                    sl_limit=sl_limit,
                )
            )
        return tuple(result)


class AmendBatchOrders(m.Symbol, m.Write):
    execution: ClassVar[m.Execution] = 'native_batch'
    order: tuple[tuple[str, m.Amount, m.Amount], ...] = Field(min_length=2)
    unit: Literal['base'] | None = None

    def changes(self) -> tuple[AmendOrder, ...]:
        return tuple(
            AmendOrder(
                symbol=self.symbol,
                order_id=oid,
                price=None if p == '-' else p,
                quantity=None if q == '-' else q,
                unit=self.unit,
            )
            for oid, p, q in self.order
        )


type Batch = PlaceBatchOrders | AmendBatchOrders | CancelOrder


type PermissionScope = Literal['key_wide', 'spot_and_margin', 'spot', 'parent_key', 'portfolio']


class Capabilities(StrategyFeatures):
    display_quantity_field: Literal['icebergQty', 'displayvol'] | None = None
    display_post_only: bool = False
    display_attached: bool = False
    permission_scope: PermissionScope | None = Field(default=None, exclude_if=lambda v: v is None)
    candle_retention_limit: int | None = Field(default=None, gt=0, exclude_if=lambda v: v is None)
    market_buy_units: tuple[Unit, ...]
    market_sell_units: tuple[Unit, ...]
    limit_units: tuple[Unit, ...] = ('base',)
    market_order: bool = True
    limit_order: bool = True
    post_only: bool = True
    time_in_force: tuple[m.TimeInForce, ...] = ('gtc', 'ioc', 'fok')
    cancel_limit: int | None = 1
    recent_limit: int = 50
    amend_reduction_only: bool = False
    attached_time_in_force: tuple[m.TimeInForce, ...] = ()
    buy_bracket: bool = False
    oco_buy_limit_required: bool = False
    bracket_stop_limit: bool = False
    bracket_sides: tuple[Literal['buy', 'sell'], ...] = ()
    cash_algo_types: tuple[str, ...] = ()
    exit_order_types: tuple[Literal['market', 'limit'], ...] = ()
    exit_trigger_types: tuple[Literal['last'], ...] = ()
    attached_market_buy_units: tuple[Unit, ...] = ()
    attached_market_sell_units: tuple[Unit, ...] = ()

    def describe(self) -> dict[str, object]:
        return super().describe() | {'unit_required_for_quantity': True, 'scope': 'cash'}

    def choices(self, model: type[m.Request], name: str) -> tuple[object, ...]:
        if name == 'algo_type':
            return self.cash_algo_types
        if model is PlaceAlgoOrder and name in ('tp_type', 'sl_type'):
            return self.exit_trigger_types
        if model is PlaceOrder and name == 'unit':
            return tuple(
                dict.fromkeys((*self.limit_units, *self.market_buy_units, *self.market_sell_units))
            )
        return super().choices(model, name)

    def visible(self, model: type[m.Request], name: str) -> bool:
        if not super().visible(model, name):
            return False
        if model is PlaceOrder:
            if name == 'display_quantity':
                return self.display_quantity_field is not None
            return self.buy_bracket if name == 'bracket' else self.attachment_field(name)
        if model is PlaceAlgoOrder:
            return {
                'bracket': bool(self.bracket_sides),
                'tp_limit': 'limit' in self.exit_order_types,
                'sl_limit': 'limit' in self.exit_order_types,
            }.get(name, True)
        return not (model is AmendOrder and name == 'price' and self.amend_reduction_only)

    def check_exits(self, order: PlaceOrder) -> None:
        if order.bracket:
            if (
                not self.buy_bracket
                or order.side != 'buy'
                or order.post_only
                or order.time_in_force not in ('gtc', None)
            ):
                raise UnsupportedError(
                    'Bracket requires a cash market buy or a taker-eligible GTC limit buy',
                    capability='buy_bracket',
                )
            return
        if not self.attached_protection:
            raise UnsupportedError(
                'No native attached cash exits', capability='attached_protection'
            )
        if order.order_type == 'market':
            buy = order.side == 'buy'
            units = self.attached_market_buy_units if buy else self.attached_market_sell_units
            if order.unit not in units:
                raise UnsupportedError(
                    'Cannot attach protection in this market unit',
                    capability='attached_market_buy_units' if buy else 'attached_market_sell_units',
                )
        elif order.time_in_force and order.time_in_force not in self.attached_time_in_force:
            raise UnsupportedError(
                'Unsupported policy for attached exits', capability='attached_time_in_force'
            )
        for source in (order.tp_type, order.sl_type):
            if source and source not in self.attached_trigger_types:
                raise UnsupportedError(
                    'Unsupported cash trigger source', capability='attached_trigger_types'
                )
        if self.attached_limit_required and not order.limit_only:
            raise UnsupportedError(
                'Specify a limit for every cash exit', capability='attached_limit_required'
            )
        if order.has_limits and not self.attached_limit_protection:
            raise UnsupportedError(
                'Limit exits unavailable', capability='attached_limit_protection'
            )

    def check_algo(self, order: PlaceAlgoOrder) -> None:
        if order.bracket:
            if self.bracket_stop_limit != (len(order.bracket) == 3):
                raise UnsupportedError(
                    'Incorrect bracket execution terms', capability='bracket_stop_limit'
                )
            if order.side not in self.bracket_sides:
                raise UnsupportedError(
                    'Unsupported side for a cash bracket', capability='bracket_sides'
                )
            return
        if len(order.legs()) == 2 and not self.oco:
            raise UnsupportedError('No native paired cash triggers', capability='oco')
        if (
            len(order.legs()) == 2
            and self.oco_buy_limit_required
            and order.side == 'buy'
            and not order.limit_only
        ):
            raise UnsupportedError(
                'A base-sized cash OCO buy requires both execution limits',
                capability='oco_buy_limit_required',
            )
        if order.tp_type == 'mark' or order.sl_type == 'mark':
            raise UnsupportedError('Cash exits use the last trade', capability='exit_trigger_types')
        for leg in order.legs():
            if ('limit' if leg.limit is not None else 'market') not in self.exit_order_types:
                raise UnsupportedError(
                    'Unsupported cash exit execution', capability='exit_order_types'
                )

    def check_batch(self, request: Batch) -> None:
        if (
            isinstance(request, CancelOrder)
            and self.cancel_limit is not None
            and len(request.order_ids) > self.cancel_limit
        ):
            raise UnsupportedError('Too many cash cancellation IDs', capability='cancel_limit')
        if isinstance(request, PlaceBatchOrders):
            if self.batch_limit is not None and len(request.order) > self.batch_limit:
                raise UnsupportedError('Too many cash orders', capability='batch_limit')
            for order in request.rows():
                if order.attached and not self.batch_protection:
                    raise UnsupportedError(
                        'No native attachments for this batch', capability='batch_protection'
                    )
                self.check(order)
        if isinstance(request, AmendBatchOrders):
            if len(request.order) > self.amend_batch_limit:
                raise UnsupportedError('Too many cash amendments', capability='amend_batch_limit')
            for change in request.changes():
                self.check(change)

    def check(self, request: m.Request) -> None:
        super().check(request)
        if isinstance(request, (GetOpenAlgoOrders, GetAlgoOrder, CancelAlgoOrder)):
            if request.algo_type not in self.cash_algo_types:
                raise UnsupportedError(
                    'Unsupported cash strategy type', capability='cash_algo_types'
                )
            if (
                isinstance(request, GetAlgoOrder)
                and request.algo_client_id
                and not self.algo_client_lookup
            ):
                raise UnsupportedError(
                    'Cash strategy requires an exchange ID', capability='algo_client_lookup'
                )
        if isinstance(request, PlaceAlgoOrder):
            self.check_algo(request)
        if isinstance(request, AmendOrder):
            if self.amend_reduction_only and request.price is not None:
                raise UnsupportedError(
                    'Only quantity reductions are native', capability='amend_reduction_only'
                )
            if not self.partial_amend and (request.quantity is None or request.price is None):
                raise UnsupportedError(
                    'Specify both price and total quantity', capability='partial_amend'
                )
        if isinstance(request, (CancelOrder, PlaceBatchOrders, AmendBatchOrders)):
            self.check_batch(request)
        if isinstance(request, m.Recent) and not 1 <= request.limit <= self.recent_limit:
            raise UnsupportedError('Spot page size outside range', capability='recent_limit')
        if isinstance(request, PlaceOrder):
            self.check_placement(request)

    def check_placement(self, request: PlaceOrder) -> None:
        if request.display_quantity is not None and (
            not self.display_quantity_field
            or request.tif != 'gtc'
            or (request.post_only and not self.display_post_only)
            or (request.attached and not self.display_attached)
        ):
            raise UnsupportedError(
                'Unsupported display size or limit policy', capability='display_quantity_field'
            )
        if request.attached:
            self.check_exits(request)
        units = self.market_buy_units if request.side == 'buy' else self.market_sell_units
        if request.unit not in (self.limit_units if request.order_type == 'limit' else units):
            raise UnsupportedError(
                'No native spot size in this unit', capability='spot_quantity_unit'
            )
        if not (self.limit_order if request.order_type == 'limit' else self.market_order):
            raise UnsupportedError('Unsupported spot order type', capability='order_type')


def precision(value: object) -> Decimal:
    if not re.fullmatch(r'(?:[0-9]|1[0-8])', str(value)):
        raise ValueError('Invalid venue precision')
    return Decimal(1).scaleb(-int(str(value)))


def optional(value: object) -> Decimal | None:
    if value in (None, ''):
        return None
    # Some venues use zero for disabled limits and publish >18 digit ceilings.
    if not isinstance(value, str) or not re.fullmatch(r'[0-9]{1,32}(?:\.[0-9]{1,18})?', value):
        raise ValueError('Invalid spot limit')
    return Decimal(value) or None


def asset(value: object) -> str:
    name = text(value)
    if not re.fullmatch(r'[A-Za-z0-9\u3400-\u9fff]{1,32}', name):
        raise ValueError('Invalid spot asset')
    return name


def within(
    value: Decimal, low: Decimal | None, high: Decimal | None, step: Decimal | None = None
) -> None:
    if (low and value < low) or (high and value > high) or (step and value % step):
        raise ValueError('Quantity, price or amount violates spot rules')


class Instrument(m.Pair):
    product: Literal['spot'] = 'spot'
    price_tick: Decimal = Field(gt=0)
    price_min: Decimal | None = None
    price_max: Decimal | None = None
    step: Decimal = Field(gt=0)
    minimum: Decimal | None = Field(gt=0)
    display_allowed: bool | None = Field(default=None, exclude_if=lambda v: v is None)
    display_max_parts: int | None = Field(
        default=None, gt=0, strict=True, exclude_if=lambda v: v is None
    )
    order_rule_gap: str | None = Field(default=None, exclude_if=lambda v: v is None)
    limit_max: Decimal | None = None
    maker_max: Decimal | None = None
    market_max: Decimal | None = None
    market_min: Decimal | None = None
    market_step: Decimal | None = None
    quote_step: Decimal | None = None
    min_notional: Decimal | None = None
    max_notional: Decimal | None = None
    market_min_notional: Decimal | None = None
    market_max_notional: Decimal | None = None
    amend_allowed: bool | None = Field(default=None, exclude_if=lambda v: v is None)
    market_quote: bool = True
    order_types: tuple[str, ...] = ('LIMIT', 'MARKET', 'LIMIT_MAKER')
    sides: tuple[str, ...] = ('buy', 'sell')

    def require_order_rules(self) -> None:
        if self.order_rule_gap or self.minimum is None:
            field = self.order_rule_gap or 'minimum'
            raise UnsupportedError(f'Unverified spot order rule: {field}', capability='instrument')

    def validate_order(self, order: PlaceOrder) -> None:
        self.require_order_rules()
        market = order.order_type == 'market'
        kind = 'LIMIT_MAKER' if order.post_only else order.order_type.upper()
        if order.side not in self.sides or kind not in self.order_types:
            raise UnsupportedError('Unsupported spot instrument or side', capability='instrument')
        for price in (order.tp, order.sl, order.tp_limit, order.sl_limit, *(order.bracket or ())):
            if price is not None:
                within(positive(price), self.price_min, self.price_max, self.price_tick)
        qty = positive(order.quantity)
        if order.unit == 'quote':
            if not market or not self.market_quote:
                raise UnsupportedError(
                    'Quote size unavailable for this pair', capability='market_quote'
                )
            within(qty, self.market_min_notional, self.market_max_notional, self.quote_step)
            return
        within(qty, self.minimum, None, self.step)
        if order.display_quantity is not None:
            if not self.display_allowed:
                raise UnsupportedError(
                    'No native display size for this pair', capability='display_allowed'
                )
            display = positive(order.display_quantity)
            within(display, self.minimum, self.limit_max, self.step)
            if self.display_max_parts and qty > display * self.display_max_parts:
                raise ValueError('Too many visible slices')
        if market:
            within(qty, self.market_min, self.market_max, self.market_step)
        else:
            within(qty, None, (self.maker_max if order.post_only else None) or self.limit_max)
            price = positive(order.price)
            within(price, self.price_min, self.price_max, self.price_tick)
            within(price * qty, self.min_notional, self.max_notional)

    def validate_algo(self, order: PlaceAlgoOrder) -> None:
        if order.bracket:
            limit, stop, *execution = order.bracket
            prices = [(stop, limit), *((stop, px) for px in execution)]
        else:
            prices = [(leg.trigger, leg.limit) for leg in order.legs()]
        for trigger, price in prices:
            within(positive(trigger), self.price_min, self.price_max, self.price_tick)
            self.validate_order(
                PlaceOrder(
                    symbol=order.symbol,
                    side=order.side,
                    quantity=order.quantity,
                    unit='base',
                    order_type='market' if price is None else 'limit',
                    price=price,
                )
            )

    def validate_amend(self, req: AmendOrder) -> None:
        self.require_order_rules()
        if self.amend_allowed is False:
            raise UnsupportedError(
                'Amendments unavailable for this pair', capability='amend_allowed'
            )
        if req.price is not None:
            within(positive(req.price), self.price_min, self.price_max, self.price_tick)
        if req.quantity is not None:
            within(positive(req.quantity), self.minimum, self.limit_max, self.step)
        if req.price is not None and req.quantity is not None:
            within(
                positive(req.price) * positive(req.quantity), self.min_notional, self.max_notional
            )
