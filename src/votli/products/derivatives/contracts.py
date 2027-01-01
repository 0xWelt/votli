"""Common operations verified for additional derivative series."""

from votli.core import models as m
from votli.products.derivatives import models as dm
from votli.products.derivatives.capabilities import DerivativeCapabilities
from votli.products.strategies import GetStrategy, PlaceIcebergOrder, PlaceTwapOrder


# Only copy limits for operations verified on the selected book.
_TERMS: dict[type[m.Request], tuple[str, ...]] = {
    GetStrategy: ('strategy',),
    PlaceTwapOrder: ('twap',),
    PlaceIcebergOrder: ('iceberg_max_children',),
    m.GetOrderHistory: ('order_history_window_days', 'order_history_retention_days'),
    m.GetFillHistory: ('fill_history_window_days', 'fill_history_retention_months'),
    dm.GetLongShortRatio: ('long_short_samples', 'long_short_periods', 'long_short_limit'),
    dm.GetLeverage: ('isolated_hedge_leverage',),
    dm.GetMarginMode: ('margin_mode_scope',),
    dm.GetMaxOrderSize: ('max_size_scope', 'max_size_price_types'),
    dm.GetPositionMode: ('position_mode_scope', 'position_mode_reference'),
    dm.GetPositionTiers: ('tier_margin_mode',),
    dm.GetPositionHistory: ('position_history_kind',),
    dm.GetAlgoOrder: ('algo_client_lookup', 'algo_lookup_types'),
    dm.PlaceBatchOrders: (
        'batch_limit',
        'batch_time_in_force',
        'batch_stp_modes',
        'batch_stp_required',
        'batch_account',
        'batch_protection',
    ),
    dm.AmendOrder: ('partial_amend', 'amend_replaces_order'),
    dm.AmendBatchOrders: ('amend_batch_limit',),
    m.CancelAllOrders: ('cancel_all_limit', 'cancel_all_kinds'),
    dm.PlaceAlgoOrder: (
        'position_limit_protection',
        'position_limit_required',
        'position_trigger_types',
        'paired_protection',
        'oco',
    ),
    dm.AmendAlgoOrder: ('amend_oco',),
    dm.PlaceBatchAlgoOrders: ('algo_batch_limit',),
    dm.PlaceTriggerOrder: (
        'trigger_direction',
        'trigger_validity_hours',
        'trigger_order_types',
        'trigger_price_types',
        'trigger_close_modes',
    ),
    dm.PlaceTrailingStop: (
        'trailing_scope',
        'trailing_callbacks',
        'trailing_trigger_types',
        'trailing_price_matches',
        'trailing_activation_required',
    ),
    dm.ClosePosition: ('close_position_method',),
}


def native_contract(
    source: DerivativeCapabilities,
    *,
    funding: bool = True,
    candle_window_days: int | None = None,
    inverse: bool = False,
    multi_cancel: bool = False,
    ratios: bool = False,
    precheck: bool = False,
    precheck_margin_modes: tuple[str, ...] = (),
    extra: tuple[type[m.Request], ...] = (),
    margin_modes: tuple[str, ...] | None = None,
) -> DerivativeCapabilities:
    # Opt in to individual operations. Account settings and mass actions have broader scopes.
    operations: set[type[m.Request]] = {
        m.GetInstrument,
        m.GetInstruments,
        m.GetTicker,
        m.GetOrderBook,
        m.GetRecentTrades,
        m.GetCandles,
        m.GetOpenInterest,
        m.GetIndexPrice,
        m.GetMarkPrice,
        m.GetPositions,
        m.GetBalance,
        m.GetFeeRates,
        m.GetPermissions,
        m.GetOrder,
        m.GetOpenOrders,
        dm.GetOpenAlgoOrders,
        m.GetFills,
        dm.PlaceOrder,
        dm.CancelOrder,
        *extra,
    }
    if funding:
        operations.update((m.GetFundingRate, m.GetFundingRateHistory))
    enabled = source.operations.intersection(operations)
    terms = {key for operation in enabled for key in _TERMS.get(operation, ())}
    return DerivativeCapabilities(
        operations=enabled,
        order_precheck=source.order_precheck if precheck else None,
        precheck_margin_modes=(precheck_margin_modes or source.precheck_margin_modes)
        if precheck
        else (),
        order_client_lookup=source.order_client_lookup,
        order_client_input=source.order_client_input,
        native_unit=m.QuantityUnit.CONTRACT if inverse else source.native_unit,
        explicit_unit=source.explicit_unit,
        balance_asset_required=inverse,
        order_margin_modes=margin_modes or source.order_margin_modes,
        entry_leverage_required=source.entry_leverage_required,
        position_modes=source.position_modes,
        limit_order=source.limit_order,
        market_order=source.market_order,
        attached_protection=source.attached_protection,
        dynamic_protection=ratios and source.dynamic_protection,
        split_take_profit=ratios and source.split_take_profit,
        attached_limit_protection=source.attached_limit_protection,
        attached_limit_required=source.attached_limit_required,
        shared_attached_trigger=source.shared_attached_trigger,
        attached_default_trigger=source.attached_default_trigger,
        attached_trigger_types=source.attached_trigger_types,
        post_only=source.post_only,
        order_stp_modes=() if inverse else source.order_stp_modes,
        stp_time_in_force=() if inverse else source.stp_time_in_force,
        limit_price_matches=() if inverse else source.limit_price_matches,
        time_in_force=tuple(tif for tif in source.time_in_force if not inverse or tif != 'gtd'),
        reduce_only=source.reduce_only,
        hedge_reduce_only_via=source.hedge_reduce_only_via,
        trigger_filter=source.trigger_filter,
        trailing_filter=source.trailing_filter,
        recent_trades_limit=source.recent_trades_limit,
        book_limit=source.book_limit,
        book_depths=source.book_depths,
        candle_intervals=source.candle_intervals,
        candle_limit=source.candle_limit,
        candle_page_limit=source.candle_page_limit,
        candle_page_days=source.candle_page_days,
        candle_window=source.candle_window and m.GetCandles in enabled,
        candle_window_days=candle_window_days,
        funding_history_window=source.funding_history_window and m.GetFundingRateHistory in enabled,
        funding_history_limit=source.funding_history_limit if funding else 0,
        cancel_limit=source.cancel_limit if multi_cancel else 1,
        **source.model_dump(include=terms),
    )
