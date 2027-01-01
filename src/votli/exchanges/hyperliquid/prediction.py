"""The Hyperliquid prediction product shares its network with spot and perpetuals."""

from typing import TYPE_CHECKING

from votli.core import models as m
from votli.core.capabilities import Features as BaseFeatures
from votli.core.exchange import Module, Operation, Registry
from votli.exchanges.hyperliquid import history, outcomes, trade
from votli.exchanges.hyperliquid import outcome_orders as orders
from votli.exchanges.hyperliquid.client import NETWORK
from votli.products import prediction


if TYPE_CHECKING:
    from collections.abc import Callable

    from votli.core.values import Row
    from votli.products.native import Send


OPERATIONS: Registry = {'market': {'get_instrument': m.GetInstrument}}


class Features(BaseFeatures):
    market_id: str = 'outcome'
    outcome_id: str = 'side_index'
    book_limit: int = 20
    network: str = 'mainnet'
    native_unit: str = 'base'
    account_scope: str = 'address'
    signature: str = 'external_l1'
    fill_window: int = 2000
    order_window: int = history.ORDER_WINDOW
    fill_history_window: int = history.FILL_RETENTION
    unit_required_for_quantity: bool = True
    time_in_force: tuple[str, ...] = ('gtc', 'ioc', 'alo')
    limit_order: bool = True
    market_order: bool = False
    reduce_only: bool = False
    order_client_lookup: bool = True
    size_decimals: int = 0

    def visible(self, model: type[m.Request], field: str) -> bool:
        return self.supports(model) and field != 'reduce_only'


class Market(Module['HyperliquidOutcomes']):
    _registry = OPERATIONS

    async def get_instrument(self, symbol: str) -> outcomes.Instrument:
        self._exchange.capabilities.require(m.GetInstrument)
        with self._exchange.scope():
            return (await outcomes.catalog()).resolve(symbol)

    get_events = Operation(outcomes.GetEvents)
    get_event = Operation(prediction.GetEvent)
    get_resolution = Operation(prediction.GetResolution)
    get_instruments = Operation(outcomes.GetInstruments)
    get_ticker = Operation(outcomes.GetTicker)
    get_order_book = Operation(outcomes.GetOrderBook)


class Account(Module):
    _registry = OPERATIONS
    get_balance = Operation(orders.GetBalance)
    get_positions = Operation(orders.GetPositions)


class Trade(Module):
    _registry = OPERATIONS
    get_order = Operation(orders.GetOrder)
    get_open_orders = Operation(orders.GetOpenOrders)
    get_fills = Operation(orders.GetFills)
    get_order_history = Operation(orders.GetOrderHistory)
    get_fill_history = Operation(orders.GetFillHistory)
    place_order = Operation(orders.PlaceOrder)
    cancel_order = Operation(orders.CancelOrder)


ACTIONS = frozenset(v for group in OPERATIONS.values() for v in group.values())


class HyperliquidOutcomes(prediction.Prediction):
    name = 'hyperliquid'
    network_scope = NETWORK
    operations = OPERATIONS
    capabilities = Features(
        operations=ACTIONS, public_reads=frozenset(v for v in ACTIONS if not issubclass(v, m.Write))
    )

    def __init__(self, *, sink: Callable[[Row], None] | None = None):
        super().__init__(sink=sink)
        self.market = Market(self)
        self.account = Account(self)
        self.trade = Trade(self)

    async def _prepare(self, req: m.Write) -> Row:
        if isinstance(req, (orders.PlaceOrder, orders.CancelOrder)):
            return await orders.prepare(req)
        return await super()._prepare(req)

    async def _authorize(self, req: m.Write, plan: Row) -> Send:
        if isinstance(req, (orders.PlaceOrder, orders.CancelOrder)):
            native = req.model_copy(update={'symbol': plan['coin']})
            return await trade.authorize(native, plan)
        return await super()._authorize(req, plan)

    async def _read(self, req: m.Request) -> Row:
        if isinstance(req, (orders.GetOrderHistory, orders.GetFillHistory)):
            return await orders.archive(req)
        if isinstance(req, (orders.GetBalance, orders.GetPositions)):
            return await orders.inventory(req)
        if isinstance(req, (orders.GetOrder, orders.GetOpenOrders, orders.GetFills)):
            return await orders.reconcile(req)
        return await outcomes.read(req)
