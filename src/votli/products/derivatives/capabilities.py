"""Margin, leverage, position and protection capabilities for contract markets."""

import time
from typing import ClassVar, Literal

from pydantic import Field

from votli.core import models as m
from votli.core.capabilities import require_feature
from votli.core.values import positive
from votli.products.derivatives import models as dm
from votli.products.strategies import POSITION_FIELDS, StrategyFeatures, StrategyOrder


class DerivativeCapabilities(StrategyFeatures):
    """Contract, margin, position and settlement policies."""

    strategy_positions: ClassVar[bool] = True
    native_unit: m.QuantityUnit
    wait_for_orders: bool = Field(default=False, exclude=True)
    long_short_samples: tuple[str, ...] = Field(default=(), exclude_if=lambda v: not v)
    long_short_periods: tuple[str, ...] = Field(default=(), exclude_if=lambda v: not v)
    long_short_limit: int = Field(default=0, ge=0, exclude_if=lambda v: not v)
    tier_margin_mode: bool = Field(default=False, exclude_if=lambda v: not v)
    order_history_window_days: int = Field(default=0, ge=0)
    fill_history_window_days: int = Field(default=0, ge=0)
    fill_history_retention_months: int | None = Field(default=None, gt=0)
    order_history_retention_days: int | None = Field(default=None, gt=0)
    explicit_unit: bool = Field(default=False, exclude=True)
    order_margin_modes: tuple[str, ...] = ('cross', 'isolated')
    precheck_margin_modes: tuple[str, ...] = Field(default=(), exclude_if=lambda v: not v)
    balance_asset_required: bool = False
    catalog_base_required: bool = False
    entry_leverage_required: bool = False
    leverage_write_modes: tuple[Literal['cross', 'isolated'], ...] = Field(
        default_factory=lambda data: (
            ('cross', 'isolated') if dm.SetLeverage in data['operations'] else ()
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
    trailing_trigger_types: tuple[dm.TrailingBasis, ...] = ()
    limit_price_matches: tuple[dm.LimitPriceMatch, ...] = Field(
        default=(), exclude_if=lambda v: not v
    )
    trailing_price_matches: tuple[dm.PriceMatch, ...] = ()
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
            ('last', 'mark') if dm.PlaceAlgoOrder in data.get('operations', ()) else ()
        )
    )
    position_limit_protection: bool = False
    paired_protection: Literal['oco', 'partial'] | None = None
    dynamic_protection: bool = False
    split_take_profit: bool = False
    amend_oco: bool = False
    amend_unfilled_only: bool = False
    algo_lookup_types: tuple[dm.AlgoType, ...] = ()
    algo_batch_limit: int = Field(default=0, ge=0)
    order_stp_modes: tuple[dm.SelfTradePrevention, ...] = Field(
        default=(), exclude_if=lambda v: not v
    )
    stp_time_in_force: tuple[m.TimeInForce, ...] = Field(default=(), exclude_if=lambda v: not v)
    batch_stp_required: bool = Field(default=False, exclude_if=lambda v: not v)
    batch_stp_modes: tuple[dm.SelfTradePrevention, ...] = ()
    batch_account: Literal['market-maker'] | None = None
    close_position_method: (
        Literal['close-position', 'zero-quantity', 'auto-size', 'flash-close', 'close-order'] | None
    ) = None

    def describe(self) -> dict[str, object]:
        fields = super().describe()
        fields['unit_required_for_quantity'] = (
            self.explicit_unit or self.native_unit.requires_explicit
        )
        default = dm.PositionedWrite.model_fields['position_mode'].default
        if default in self.position_modes and self.supports(dm.PlaceOrder):
            fields['default_position_mode'] = default
        return fields

    def visible(self, model: type[m.Request], name: str) -> bool:
        if not super().visible(model, name):
            return False
        flags: dict[tuple[type[m.Request], str], bool] = {
            (dm.PlaceBatchOrders, 'wait'): self.wait_for_orders and self.supports(m.WatchOrders),
            (dm.PlaceBatchOrders, 'timeout'): self.wait_for_orders and self.supports(m.WatchOrders),
            (dm.GetPositionTiers, 'margin_mode'): self.tier_margin_mode,
            (m.GetOrderHistory, 'start_time'): bool(self.order_history_window_days),
            (m.GetFillHistory, 'start_time'): bool(self.fill_history_window_days),
            (m.GetFillHistory, 'end_time'): bool(self.fill_history_window_days),
            (m.GetOrderHistory, 'end_time'): bool(self.order_history_window_days),
            (dm.PlaceTriggerOrder, 'leverage'): self.entry_leverage_required,
            (dm.PlaceBatchOrders, 'leverage'): self.entry_leverage_required,
            (dm.PlaceTriggerOrder, 'validity_hours'): bool(self.trigger_validity_hours),
            (dm.GetAlgoOrder, 'algo_type'): bool(self.algo_lookup_types),
            (dm.CancelAlgoOrder, 'algo_type'): bool(self.algo_lookup_types),
            (m.GetBalance, 'asset'): self.balance_asset_required,
            (dm.PlaceOrder, 'self_trade_prevention'): bool(self.order_stp_modes),
            (dm.PlaceBatchOrders, 'self_trade_prevention'): bool(self.batch_stp_modes),
            (dm.PlaceOrder, 'reduce_only'): self.reduce_only,
            (dm.PlaceOrder, 'price_match'): bool(self.limit_price_matches),
            (dm.PlaceOrder, 'good_till_date'): 'gtd' in self.time_in_force,
            (dm.PlaceOrder, 'protect_full_position'): self.attached_full_position,
        }
        if (model, name) in flags:
            return flags[model, name]
        if model is dm.PlaceTrailingStop:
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
        if model is dm.GetMaxOrderSize:
            return (
                name in ('symbol', self.max_size_scope)
                or (name == 'price' and self.max_size_scope != 'order_price_type')
                or (name == 'leverage' and self.max_size_scope in ('margin_mode', 'price_leverage'))
            )
        if name == 'trigger' and model in (dm.GetOpenAlgoOrders, dm.GetAlgoOrder):
            return self.trigger_filter
        return self._protection_field(model, name)

    def _protection_field(self, model: type[m.Request], name: str) -> bool:
        if name == 'trailing':
            return self.trailing_filter
        if model is dm.PlaceOrder:
            return {
                'leverage': self.entry_leverage_required,
                'tp_pct': self.dynamic_protection,
                'sl_pct': self.dynamic_protection,
                'trigger_type': self.dynamic_protection,
                'tp_quantities': self.split_take_profit,
            }.get(name, self.attachment_field(name))
        if name in ('tp_limit', 'sl_limit'):
            return model is dm.PlaceAlgoOrder and self.position_limit_protection
        return True

    def leverage_sides(self) -> tuple[str, ...]:
        if self.leverage_write_modes == ('cross',) or self.isolated_hedge_leverage == 'shared':
            return ('both',)
        return ('long', 'short', 'both')

    def choices(self, model: type[m.Request], name: str) -> tuple[object, ...]:
        if name == 'algo_type':
            return self.algo_lookup_types
        if name in ('tp_type', 'sl_type') and issubclass(model, dm.PlaceAlgoOrder):
            return self.position_trigger_types
        if name == 'position_mode' and issubclass(model, (dm.PositionedWrite, StrategyOrder)):
            return self.position_modes
        if name == 'margin_mode' and issubclass(
            model, (dm.Directional, dm.ClosePosition, dm.PlaceTrailingStop, StrategyOrder)
        ):
            if model is dm.PlaceOrder and self.precheck_margin_modes:
                return tuple(dict.fromkeys((*self.order_margin_modes, *self.precheck_margin_modes)))
            return self.order_margin_modes
        return {
            (dm.GetLongShortRatio, 'period'): self.long_short_periods,
            (dm.GetLongShortRatio, 'sample'): self.long_short_samples,
            (dm.PlaceBatchAlgoOrders, 'trigger_type'): self.position_trigger_types,
            (dm.PlaceOrder, 'self_trade_prevention'): self.order_stp_modes,
            (dm.PlaceBatchOrders, 'self_trade_prevention'): self.batch_stp_modes,
            (dm.SetLeverage, 'margin_mode'): self.leverage_write_modes,
            (dm.SetLeverage, 'position_side'): self.leverage_sides(),
            (dm.PlaceTriggerOrder, 'order_type'): self.trigger_order_types,
            (dm.PlaceTriggerOrder, 'trigger_type'): self.trigger_price_types,
            (dm.PlaceTriggerOrder, 'validity_hours'): self.trigger_validity_hours,
            (dm.PlaceOrder, 'price_match'): self.limit_price_matches,
            (dm.PlaceTrailingStop, 'price_match'): self.trailing_price_matches,
            (dm.PlaceTrailingStop, 'trigger_type'): self.trailing_trigger_types,
        }.get((model, name), super().choices(model, name))

    def required(self, model: type[m.Request], name: str) -> bool:
        return (
            (issubclass(model, StrategyOrder) and name in POSITION_FIELDS)
            or (model is dm.GetPositionTiers and name == 'margin_mode' and self.tier_margin_mode)
            or (name == 'order_price_type' and self.max_size_scope == name)
            or (
                model is dm.PlaceBatchOrders
                and name == 'self_trade_prevention'
                and self.batch_stp_required
            )
            or (
                model is dm.PlaceBatchOrders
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
                model is dm.PlaceTrailingStop
                and (
                    (name == 'price_match' and bool(self.trailing_price_matches))
                    or (name == 'trigger_type' and self.trailing_trigger_types == ('native',))
                )
            )
        )

    def _margin_modes(self, request: m.Request) -> tuple[str, ...]:
        if isinstance(request, dm.PlaceOrder) and request.precheck and self.precheck_margin_modes:
            return self.precheck_margin_modes
        return self.order_margin_modes

    def _check_wait(self, request: m.Request) -> None:
        if isinstance(request, m.WaitForOrders) and (request.wait or request.timeout is not None):
            require_feature(self.visible(type(request), 'wait'), 'wait_for_orders')
            if not (isinstance(request, m.Write) and request.submit and request.wait):
                raise ValueError('Use --timeout with --wait and --submit')

    def _check_scope(self, request: m.Request) -> None:
        self._check_wait(request)
        if isinstance(request, dm.GetLongShortRatio):
            require_feature(request.limit <= self.long_short_limit, 'long_short_limit')
            require_feature(
                bool(self.long_short_samples)
                and (request.sample is None or request.sample in self.long_short_samples),
                'long_short_samples',
            )
            require_feature(
                bool(self.long_short_periods)
                and (request.period is None or request.period in self.long_short_periods),
                'long_short_periods',
            )
        if isinstance(request, dm.GetPositionTiers):
            if self.tier_margin_mode and request.margin_mode is None:
                raise ValueError('Select cross or isolated margin for position tiers')
            require_feature(
                self.tier_margin_mode or request.margin_mode is None, 'tier_margin_mode'
            )
        if isinstance(request, m.GetFillHistory) and request.window():
            require_feature(self.fill_history_window_days > 0, 'fill_history_window')
            now = time.time_ns() // 1_000_000
            request.check_window(now, self.fill_history_window_days)
            if self.fill_history_retention_months:
                request.check_months(now, self.fill_history_retention_months)
        if isinstance(request, m.GetOrderHistory) and request.window():
            require_feature(self.order_history_window_days > 0, 'order_history_window')
            request.check_window(
                time.time_ns() // 1_000_000,
                self.order_history_window_days,
                self.order_history_retention_days,
            )
        if isinstance(request, (dm.Directional, dm.PlaceTrailingStop, dm.ClosePosition)):
            require_feature(request.margin_mode in self._margin_modes(request), 'margin_mode')
        if (
            isinstance(request, m.GetInstruments)
            and self.catalog_base_required
            and not request.base
        ):
            raise ValueError('Select a base asset for the option chain')
        if isinstance(request, m.GetBalance):
            if self.balance_asset_required and request.asset is None:
                raise ValueError('Select the native settlement asset')
            if not self.balance_asset_required and request.asset is not None:
                require_feature(False, 'balance_asset')
        if isinstance(request, (dm.GetOpenAlgoOrders, dm.GetAlgoOrder, dm.CancelAlgoOrder)):
            self._check_algo_filter(request)

    def check(self, request: m.Request) -> None:
        super().check(request)
        if isinstance(request, StrategyOrder):
            require_feature(request.position_mode in self.position_modes, 'position_mode')
            require_feature(request.margin_mode in self.order_margin_modes, 'margin_mode')
        self._check_scope(request)
        if isinstance(request, dm.PlaceTriggerOrder):
            self._check_trigger(request)
        elif isinstance(request, dm.PlaceTrailingStop):
            self._check_trailing(request)
        elif isinstance(request, m.LimitPolicy):
            self._check_policy(request)
        elif isinstance(request, dm.GetMaxOrderSize):
            self._check_size_query(request)
        elif isinstance(request, dm.SetLeverage):
            self._check_leverage(request)
        elif isinstance(request, m.GetFundingRateHistory):
            require_feature(request.limit <= self.funding_history_limit, 'funding_history_limit')
        elif isinstance(request, (dm.AmendBatchOrders, dm.AmendOrder)):
            self._check_amend(request)
        elif isinstance(request, dm.CancelOrder):
            require_feature(
                self.cancel_limit is None or len(request.order_ids) <= self.cancel_limit,
                'cancel_limit',
            )
        elif isinstance(request, (dm.PlaceAlgoOrder, dm.PlaceBatchAlgoOrders)):
            self._check_stops(request)
        elif isinstance(request, dm.GetAlgoOrder) and request.algo_client_id is not None:
            require_feature(self.algo_client_lookup, 'algo_client_lookup')

    def _check_amend(self, req: dm.AmendBatchOrders | dm.AmendOrder) -> None:
        if isinstance(req, dm.AmendOrder):
            if (req.price is None) != (req.quantity is None):
                require_feature(self.partial_amend, 'partial_amend')
            return
        require_feature(len(req.order) <= self.amend_batch_limit, 'amend_batch_limit')
        for change in req.changes():
            self.check(change)

    def _check_trigger(self, request: dm.PlaceTriggerOrder) -> None:
        require_feature(self.trigger_direction is not None, 'trigger_direction')
        require_feature(request.order_type in self.trigger_order_types, 'trigger_order_types')
        require_feature(request.trigger_type in self.trigger_price_types, 'trigger_price_types')
        if request.action == 'close':
            require_feature(
                request.position_mode in self.trigger_close_modes, 'trigger_close_modes'
            )
        if self.trigger_validity_hours and request.validity_hours is None:
            raise ValueError('Select a native trigger validity in hours')
        if request.validity_hours is not None:
            require_feature(
                request.validity_hours in self.trigger_validity_hours, 'trigger_validity_hours'
            )
        self._check_order(request.underlying())

    def _check_algo_filter(
        self, req: dm.GetOpenAlgoOrders | dm.GetAlgoOrder | dm.CancelAlgoOrder
    ) -> None:
        kind = None if isinstance(req, dm.GetOpenAlgoOrders) else req.algo_type
        if sum((req.trigger, req.trailing, kind is not None)) > 1:
            raise ValueError('Specify only one algo kind')
        if kind is not None:
            require_feature(kind in self.algo_lookup_types, 'algo_lookup_types')
        elif self.algo_lookup_types and not (
            req.trigger or req.trailing or isinstance(req, dm.GetOpenAlgoOrders)
        ):
            raise ValueError('Specify --algo-type, --trigger or --trailing')
        if req.trailing:
            require_feature(self.trailing_filter, 'trailing_filter')
        if req.trigger and not isinstance(req, dm.CancelAlgoOrder):
            require_feature(self.trigger_filter, 'trigger_filter')

    def _check_trailing(self, req: dm.PlaceTrailingStop) -> None:
        require_feature(
            self.trailing_scope == ('position' if req.full_position else 'quantity'),
            'trailing_scope',
        )
        kind = 'pct' if req.callback_pct is not None else 'distance'
        require_feature(kind in self.trailing_callbacks, 'trailing_callbacks')
        require_feature(req.trigger_type in self.trailing_trigger_types, 'trailing_trigger_types')
        if self.trailing_price_matches and req.price_match is None:
            raise ValueError('Select an explicit trailing execution price match')
        if req.price_match is not None:
            require_feature(
                req.price_match in self.trailing_price_matches, 'trailing_price_matches'
            )
        req.validate_trail(self.native_unit, explicit=self.explicit_unit)
        if self.trailing_activation_required and req.activation_price is None:
            raise ValueError('An activation price is required')

    def _check_size_query(self, request: dm.GetMaxOrderSize) -> None:
        if self.max_size_scope == 'order_price_type':
            if request.order_price_type is None:
                raise ValueError('Specify a native order price type')
            require_feature(
                request.order_price_type in self.max_size_price_types, 'max_size_price_types'
            )
            require_feature(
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
        require_feature(request.order_price_type is None, 'max_size_scope')
        if self.max_size_scope == 'price_leverage':
            require_feature(
                request.position_side is None and request.margin_mode is None, 'max_size_scope'
            )
            if request.price is None or request.leverage is None:
                raise ValueError('Provide a price and leverage')
            return
        if self.max_size_scope == 'margin_mode':
            require_feature(request.position_side is None, 'max_size_scope')
            if request.margin_mode is None:
                raise ValueError('Specify margin mode for this venue')
        else:
            require_feature(
                self.max_size_scope == 'position_side'
                and request.margin_mode is None
                and request.leverage is None,
                'max_size_scope',
            )
            if request.position_side is None:
                raise ValueError('Specify position side for this venue')

    def _check_stops(self, req: dm.PlaceAlgoOrder | dm.PlaceBatchAlgoOrders) -> None:
        if isinstance(req, dm.PlaceBatchAlgoOrders):
            require_feature(len(req.order) <= self.algo_batch_limit, 'algo_batch_limit')
            for stop in req.stops():
                self._check_protection(stop)
        else:
            self._check_protection(req)

    def _check_protection(self, request: dm.PlaceAlgoOrder) -> None:
        require_feature(
            not self.position_limit_required or request.limit_only, 'position_limit_required'
        )
        for source in (request.tp_type, request.sl_type):
            if source:
                require_feature(source in self.position_trigger_types, 'position_trigger_types')
        if request.tp is not None and request.sl is not None:
            require_feature(self.oco, 'oco')
            if isinstance(request, dm.AmendAlgoOrder):
                require_feature(self.amend_oco, 'amend_oco')
        if request.has_limits:
            require_feature(
                self.position_limit_protection and not isinstance(request, dm.AmendAlgoOrder),
                'position_limit_protection',
            )

    def _check_policy(self, request: m.LimitPolicy) -> None:
        if (
            isinstance(request, (dm.PlaceOrder, dm.PlaceBatchOrders))
            and request.self_trade_prevention is not None
            and self.stp_time_in_force
        ):
            require_feature(
                not request.post_only
                and request.tif in self.stp_time_in_force
                and (not isinstance(request, dm.PlaceOrder) or request.order_type == 'limit'),
                'stp_time_in_force',
            )
        if isinstance(request, dm.PlaceOrder):
            if request.self_trade_prevention is not None:
                require_feature(
                    request.self_trade_prevention in self.order_stp_modes, 'order_stp_modes'
                )
            self._check_order(request)
        elif isinstance(request, dm.PlaceBatchOrders):
            self._entry_leverage(request)
            require_feature(
                self.batch_limit is None or len(request.order) <= self.batch_limit, 'batch_limit'
            )
            if self.batch_stp_required and request.self_trade_prevention is None:
                raise ValueError('Choose the native self-trade prevention mode')
            if request.self_trade_prevention is not None:
                require_feature(
                    request.self_trade_prevention in self.batch_stp_modes, 'batch_stp_modes'
                )
            if any(len(row) > 2 for row in request.order):
                require_feature(self.batch_protection, 'batch_protection')

    def _check_leverage(self, request: dm.SetLeverage) -> None:
        require_feature(request.margin_mode in self.leverage_write_modes, 'leverage_write_modes')
        by_side = request.margin_mode == 'isolated' and not request.one_way
        if request.position_side != 'both':
            require_feature(
                by_side and self.isolated_hedge_leverage in ('per-side', 'both-or-side'),
                'side_leverage',
            )
        elif by_side:
            require_feature(
                self.isolated_hedge_leverage in ('shared', 'both-or-side'), 'shared_leverage'
            )

    def _entry_leverage(self, request: dm.PlaceOrder | dm.PlaceBatchOrders) -> None:
        if self.entry_leverage_required and request.action in ('open', 'batch'):
            if request.leverage is None or positive(request.leverage) % 1:
                raise ValueError('Opening this contract requires an explicit whole leverage')
        elif request.leverage is not None:
            require_feature(False, 'entry_leverage')

    def _check_attachment(self, request: dm.PlaceOrder) -> None:
        require_feature(self.attached_protection, 'attached_protection')
        require_feature(
            request.protect_full_position == self.attached_full_position, 'attached_full_position'
        )
        require_feature(
            not self.attached_market_only or request.order_type == 'market', 'attached_market_only'
        )
        if self.shared_attached_trigger and request.tp and request.sl:
            require_feature(
                (request.tp_type or 'last') == (request.sl_type or 'last'),
                'shared_attached_trigger',
            )
        for source in (request.tp_type, request.sl_type):
            if source:
                require_feature(source in self.attached_trigger_types, 'attached_trigger_types')
        require_feature(
            not self.attached_limit_required or request.limit_only, 'attached_limit_required'
        )
        require_feature(
            not request.has_limits or self.attached_limit_protection, 'attached_limit_protection'
        )

    def _check_order(self, request: dm.PlaceOrder) -> None:
        self._entry_leverage(request)
        if request.reduce_only:
            require_feature(
                self.reduce_only and (request.one_way or self.hedge_reduce_only_via is not None),
                'reduce_only',
            )
        if request.order_type == 'market':
            require_feature(self.market_order, 'market_order')
        else:
            require_feature(self.limit_order, 'limit_order')
        if request.price_match is not None:
            require_feature(request.price_match in self.limit_price_matches, 'limit_price_matches')
        if request.protect_full_position:
            require_feature(self.attached_full_position, 'attached_full_position')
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
            require_feature(self.dynamic_protection, 'dynamic_protection')
        if len(request.tp_pct or ()) > 1 or request.tp_quantities is not None:
            require_feature(self.split_take_profit, 'split_take_profit')
