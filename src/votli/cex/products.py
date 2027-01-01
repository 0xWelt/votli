"""Common operations verified for additional derivative series."""

from votli import models as m


def native_contract(
    source: m.Capabilities,
    *,
    funding: bool = True,
    inverse: bool = False,
    extra: tuple[type[m.Request], ...] = (),
    margin_modes: tuple[str, ...] | None = None,
) -> m.Capabilities:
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
        m.GetOpenAlgoOrders,
        m.GetFills,
        m.PlaceOrder,
        m.CancelOrder,
        *extra,
    }
    if funding:
        operations.update((m.GetFundingRate, m.GetFundingRateHistory))
    return m.Capabilities(
        operations=source.operations.intersection(operations),
        native_unit=m.QuantityUnit.CONTRACT if inverse else source.native_unit,
        explicit_unit=source.explicit_unit,
        balance_asset_required=inverse,
        order_margin_modes=margin_modes or source.order_margin_modes,
        entry_leverage_required=source.entry_leverage_required,
        position_modes=source.position_modes,
        position_history_kind=source.position_history_kind
        if m.GetPositionHistory in extra
        else None,
        limit_order=source.limit_order,
        market_order=source.market_order,
        attached_protection=source.attached_protection,
        attached_limit_protection=source.attached_limit_protection,
        attached_trigger_types=source.attached_trigger_types,
        post_only=source.post_only,
        time_in_force=source.time_in_force,
        reduce_only=source.reduce_only,
        hedge_reduce_only_via=source.hedge_reduce_only_via,
        trigger_filter=source.trigger_filter,
        trailing_filter=source.trailing_filter,
        recent_trades_limit=source.recent_trades_limit,
        book_limit=source.book_limit,
        book_depths=source.book_depths,
        candle_intervals=source.candle_intervals,
        candle_limit=source.candle_limit,
        funding_history_limit=source.funding_history_limit if funding else 0,
        cancel_limit=1,
    )


def trade_prefix(venue: str, product: str) -> str:
    scope = '' if product == 'usdt_perpetual' else f' --product {product}'
    return f'vt --venue {venue}{scope} trade'
