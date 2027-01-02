"""Opt-in operations, read access and shared order constraints."""

from typing import Literal

from pydantic import Field
from pydantic.alias_generators import to_snake

from votli.core import models as m
from votli.core.errors import UnsupportedError


def require_feature(enabled: bool, feature: str) -> None:
    if not enabled:
        raise UnsupportedError(feature, capability=feature)


class Features(m.Model):
    """An operation is unavailable unless its exact request type is enabled."""

    operations: frozenset[type[m.Request]] = Field(default_factory=frozenset, exclude=True)
    public_reads: frozenset[type[m.Request]] | None = Field(default=None, exclude=True)
    private_session: frozenset[type[m.Request]] = Field(default_factory=frozenset, exclude=True)

    stream_symbol_limit: int = Field(default=1, ge=1, exclude=True)
    single_symbol_streams: frozenset[type[m.PublicWatch]] = Field(
        default_factory=frozenset, exclude=True
    )

    liquidation_scope: str | None = Field(default=None, exclude=True)
    stream_depths: tuple[int, ...] = Field(default=(), exclude=True)
    stream_intervals: tuple[str, ...] = Field(default=(), exclude=True)
    stream_views: tuple[tuple[type[m.PublicWatch], int], ...] = Field(default=(), exclude=True)

    @property
    def snapshot_depths(self) -> tuple[int, ...]:
        return self.stream_depths

    @property
    def watch_depth(self) -> int:
        return (
            self.stream_depths[0]
            if self.stream_depths
            else m.WatchOrderBook.model_fields['limit'].default
        )

    def max_symbols(self, model: type[m.Request]) -> int:
        return 1 if model in self.single_symbol_streams else self.stream_symbol_limit

    def symbol_list(self, model: type[m.Request]) -> bool:
        return issubclass(model, m.PublicWatch) or (
            model is m.WatchLiquidations and self.liquidation_scope == 'symbols'
        )

    def max_age_ms(self, model: type[m.Request]) -> int | None:
        if self.supports(model):
            for watch, limit in self.stream_views:
                if watch is model:
                    return limit
        return None

    def interactive(self, model: type[m.Request]) -> bool:
        return self.supports(model) and (
            issubclass(model, m.Watch) or model in self.private_session
        )

    funding_history_window: bool = Field(default=False, exclude=True)
    candle_window: bool = False
    candle_window_days: int | None = Field(default=None, gt=0, exclude_if=lambda v: v is None)

    def describe(self) -> dict[str, object]:
        result = self.model_dump(mode='json')
        if self.supports(m.GetFundingRateHistory):
            result['funding_history_window'] = self.funding_history_window
        if not self.supports(m.GetCandles):
            result.pop('candle_window', None)
        return result

    def supports(self, model: type[m.Request]) -> bool:
        return model in self.operations

    def require(self, model: type[m.Request]) -> None:
        if not self.supports(model):
            feature = to_snake(model.__name__)
            raise UnsupportedError(feature, capability=feature)

    def execution(self, model: type[m.Write]) -> m.Execution:
        self.require(model)
        return model.execution

    def visible(self, model: type[m.Request], name: str, /) -> bool:
        if model is m.WatchLiquidations and name == 'symbol':
            return self.supports(model) and self.liquidation_scope in (
                'symbol',
                'all_or_symbol',
                'symbols',
            )
        if name in ('start_time', 'end_time'):
            if model is m.GetCandles:
                return self.candle_window and self.supports(model)
            if model is m.GetFundingRateHistory:
                return self.funding_history_window and self.supports(model)
        return self.supports(model)

    def public(self, module: str, model: type[m.Request] | None) -> bool:
        if model is not None and issubclass(model, m.Write):
            return False
        if self.public_reads is None:
            return module == 'market'
        return model is not None and model in self.public_reads


class OrderFeatures(Features):
    """Order book and execution policies shared by cash and derivative products."""

    amend_precheck: Literal['edit_preview'] | None = Field(
        default=None, exclude_if=lambda v: v is None
    )
    order_precheck: m.OrderPrecheck | None = Field(default=None, exclude_if=lambda v: v is None)
    order_client_lookup: bool = True
    order_client_input: bool = False
    recent_trades_limit: int = Field(default=0, ge=0)
    # A full snapshot has no server-side depth parameter. The caller selects the top levels.
    book_limit: int | None = Field(default=0, ge=0)
    book_depths: tuple[int, ...] = ()
    candle_intervals: tuple[str, ...] = ()
    candle_limit: int = Field(default=0, ge=0)
    candle_page_limit: int | None = Field(default=None, gt=0, exclude_if=lambda v: v is None)
    candle_page_days: int | None = Field(default=None, gt=0, exclude_if=lambda v: v is None)
    market_order: bool = False
    limit_order: bool = False
    time_in_force: tuple[m.TimeInForce, ...] = ()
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
    batch_time_in_force: tuple[m.TimeInForce, ...] = Field(
        default_factory=lambda data: data['time_in_force'] if data['batch_limit'] != 0 else ()
    )
    cancel_all_limit: int | None = Field(default=None, gt=0)
    cancel_all_kinds: tuple[m.CancelKind, ...] = ()
    cancel_limit: int | None = Field(default=0, ge=0)

    def execution(self, model: type[m.Write]) -> m.Execution:
        kind = super().execution(model)
        if kind == 'single_or_batch' and self.cancel_limit in (0, 1):
            return 'native'
        return kind

    def required(self, _model: type[m.Request], _name: str, /) -> bool:
        return False

    def visible(self, model: type[m.Request], name: str) -> bool:
        if not super().visible(model, name):
            return False
        if name == 'precheck':
            return issubclass(model, m.Precheck) and self.precheck_kind(model) is not None
        if issubclass(model, m.ClientReference) and name == 'client_id':
            return self.order_client_input
        if model is m.GetOrder and name == 'client_id':
            return self.order_client_lookup
        if name == 'algo_client_id':
            return self.algo_client_lookup
        return True

    def precheck_kind(self, model: type[m.Precheck]) -> str | None:
        if model.precheck_feature == 'amend_precheck':
            return self.amend_precheck
        return self.order_precheck

    def attachment_field(self, name: str) -> bool:
        if name in ('tp_type', 'sl_type'):
            return bool(self.attached_trigger_types)
        if name in ('tp_limit', 'sl_limit'):
            return self.attached_limit_protection
        return name not in ('tp', 'sl') or self.attached_protection

    def choices(self, model: type[m.Request], name: str) -> tuple[object, ...]:
        """Native choices for a single field. Validate the combination at execution."""
        options: dict[tuple[type[m.Request], str], tuple[object, ...]] = {
            (m.WatchOrderBook, 'limit'): self.stream_depths,
            (m.WatchCandles, 'interval'): self.stream_intervals,
            (m.CancelAllOrders, 'order_kind'): self.cancel_all_kinds,
        }
        if (model, name) in options:
            return options[model, name]
        if issubclass(model, m.LimitPolicy) and name == 'time_in_force':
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

    @property
    def snapshot_depths(self) -> tuple[int, ...]:
        return tuple(
            d
            for d in self.stream_depths
            if (self.book_limit is None or d <= self.book_limit)
            and (not self.book_depths or d in self.book_depths)
        )

    def check_depth(self, request: m.GetOrderBook | m.WatchOrderBook) -> None:
        if isinstance(request, m.WatchOrderBook) and self.stream_depths:
            require_feature(request.limit in self.stream_depths, 'book_depths')
            return
        require_feature(self.book_limit is None or request.limit <= self.book_limit, 'book_limit')
        require_feature(not self.book_depths or request.limit in self.book_depths, 'book_depths')

    def check_liquidations(self, request: m.WatchLiquidations) -> None:
        require_feature(self.liquidation_scope is not None, 'liquidation_scope')
        if self.liquidation_scope == 'symbols':
            require_feature(bool(request.symbols), 'liquidation_symbol')
            require_feature(len(request.symbols) <= self.max_symbols(type(request)), 'multi_symbol')
            if len(set(request.symbols)) != len(request.symbols):
                raise ValueError('Expected distinct subscription symbols')
            return
        require_feature(not isinstance(request.symbol, tuple), 'multi_symbol')
        require_feature(
            self.liquidation_scope == 'all_or_symbol'
            or (request.symbol is not None) == (self.liquidation_scope == 'symbol'),
            'liquidation_symbol',
        )

    def check(self, request: m.Request) -> None:
        self.require(type(request))
        if isinstance(request, m.WatchLiquidations):
            self.check_liquidations(request)
        if isinstance(request, m.Precheck) and request.precheck:
            require_feature(self.visible(type(request), 'precheck'), request.precheck_feature)
        if isinstance(request, m.ClientReference) and request.client_id is not None:
            require_feature(self.order_client_input, 'order_client_input')
        if isinstance(request, m.GetOrder) and request.client_id is not None:
            require_feature(self.order_client_lookup, 'order_client_lookup')
        elif isinstance(request, m.GetRecentTrades):
            require_feature(request.limit <= self.recent_trades_limit, 'recent_trades_limit')
        elif isinstance(request, (m.GetOrderBook, m.WatchOrderBook)):
            self.check_depth(request)
        elif isinstance(request, m.WatchCandles):
            require_feature(request.interval in self.stream_intervals, 'candle_interval')
        elif isinstance(request, m.GetCandles):
            require_feature(request.interval in self.candle_intervals, 'candle_interval')
            require_feature(request.limit <= self.candle_limit, 'candle_limit')
        elif isinstance(request, m.CancelAllOrders):
            require_feature(request.order_kind in self.cancel_all_kinds, 'cancel_all_kinds')
        elif isinstance(request, m.LimitPolicy):
            if request.post_only:
                require_feature(self.post_only, 'post_only')
            if request.time_in_force is not None:
                choices = self.batch_time_in_force if request.batch else self.time_in_force
                require_feature(request.time_in_force in choices, 'time_in_force')
