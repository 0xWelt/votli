"""Shared derivative account operations. Each product binds bills at its native scope."""

from votli.core import models as m
from votli.core.exchange import Module, Operation, Registry, Subscription
from votli.products.derivatives import models as dm


OPERATIONS: Registry = {}


class Account(Module):
    _registry = OPERATIONS
    adjust_isolated_margin = Operation(dm.AdjustIsolatedMargin)
    get_position_mode = Operation(dm.GetPositionMode)
    set_position_mode = Operation(dm.SetPositionMode)
    get_margin_mode = Operation(dm.GetMarginMode)
    set_margin_mode = Operation(dm.SetMarginMode)
    get_leverage = Operation(dm.GetLeverage)
    set_leverage = Operation(dm.SetLeverage)
    get_max_order_size = Operation(dm.GetMaxOrderSize)
    get_leverage_brackets = Operation(dm.GetLeverageBrackets)
    get_fee_rates = Operation(m.GetFeeRates)
    get_permissions = Operation(m.GetPermissions)
    get_balance = Operation(m.GetBalance)
    watch_balance = Subscription(m.WatchBalance)
    get_positions = Operation(m.GetPositions)
    watch_positions = Subscription(m.WatchPositions)
    get_position_history = Operation(dm.GetPositionHistory)
