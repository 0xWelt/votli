"""Native Limitless prediction contracts."""

from typing import TYPE_CHECKING

from votli.core import models as m
from votli.core.capabilities import Features as BaseFeatures
from votli.core.exchange import Module, Operation, Registry
from votli.core.transport import Network
from votli.exchanges.limitless import approval, client, history, market, order, read, trade
from votli.products import prediction


if TYPE_CHECKING:
    from collections.abc import Callable

    from votli.core.values import Row
    from votli.products.native import Send


OPERATIONS: Registry = {'market': {'get_instrument': m.GetInstrument}}


class Features(BaseFeatures):
    market_id: str = 'exact_slug'
    outcome_id: str = 'clob_token_id'
    network: str = 'base'
    book_sides: tuple[str, ...] = ('yes',)
    book_quantity_unit: str = 'raw'
    public_rpc: str = approval.HOST
    chain_id: int = approval.CHAIN
    wallet_approval: bool = False
    authentication: str = 'scoped_hmac'
    order_client_lookup: bool = True
    group_positions: bool = False
    delegated_signing: bool = False
    trading_scope: str = 'trading'
    order_models: tuple[str, ...] = ('clob',)
    signature: str = 'external_eoa'
    time_in_force: tuple[str, ...] = ('gtc', 'fak', 'fok')
    limit_order: bool = True
    market_order: bool = True
    post_only: bool = True
    native_unit: str = 'share'
    market_buy_unit: str = 'quote'
    unit_required_for_quantity: bool = True
    amount_decimals: int = 6
    expiration: bool = False
    page_limit: int = 25
    recent_trades_limit: int = history.TRADE_LIMIT
    market_models: tuple[str, ...] = ('clob', 'amm')


class Market(Module['Limitless']):
    _registry = OPERATIONS

    async def get_instrument(self, symbol: str) -> market.Instrument:
        self._exchange.capabilities.require(m.GetInstrument)
        with self._exchange.scope():
            return market.instrument(await market.resolve(symbol))

    resolve_series = Operation(market.ResolveSeries)
    get_timeline = Operation(market.GetTimeline)
    get_events = Operation(market.GetEvents)
    get_event = Operation(prediction.GetEvent)
    get_instruments = Operation(market.GetInstruments)
    get_order_book = Operation(m.GetOrderBook)
    get_ticker = Operation(m.GetTicker)
    get_price_history = Operation(history.GetPriceHistory)
    get_recent_trades = Operation(history.GetRecentTrades)
    get_resolution = Operation(prediction.GetResolution)


class Account(Module):
    _registry = OPERATIONS
    get_positions = Operation(read.GetPositions)
    get_permissions = Operation(read.GetPermissions)
    get_balance = Operation(approval.GetBalance)
    check_approval = Operation(approval.CheckApproval)


class Trade(Module):
    _registry = OPERATIONS
    place_order = Operation(order.PlaceOrder)
    cancel_order = Operation(order.CancelOrder)
    get_order = Operation(read.GetOrder)
    get_open_orders = Operation(read.GetOpenOrders)
    get_order_history = Operation(read.GetOrderHistory)
    get_fills = Operation(read.GetFills)


class Limitless(prediction.Prediction):
    name = 'limitless'
    network_scope = Network(frozenset({client.HOST, approval.HOST}), account=name)
    operations = OPERATIONS
    capabilities = Features(
        operations=frozenset(v for group in OPERATIONS.values() for v in group.values()),
        public_reads=frozenset(OPERATIONS['market'].values())
        | {approval.GetBalance, approval.CheckApproval},
    )

    def __init__(self, *, sink: Callable[[Row], None] | None = None):
        super().__init__(sink=sink)
        self.market = Market(self)
        self.account = Account(self)
        self.trade = Trade(self)

    async def _prepare(self, req: m.Write) -> Row:
        if isinstance(req, (order.PlaceOrder, order.CancelOrder)):
            return await trade.prepare(req)
        return await super()._prepare(req)

    async def _authorize(self, req: m.Write, plan: Row) -> Send:
        if isinstance(req, (order.PlaceOrder, order.CancelOrder)):
            return await trade.authorize(req, plan)
        return await super()._authorize(req, plan)

    async def _read(self, req: m.Request) -> Row:
        if isinstance(req, history.GetRecentTrades):
            return await history.trades(req)
        if isinstance(req, history.GetPriceHistory):
            return await history.prices(req)
        if isinstance(req, (approval.GetBalance, approval.CheckApproval)):
            return await approval.inspect(req)
        if isinstance(
            req,
            (
                read.GetPermissions,
                read.GetOrder,
                read.GetFills,
                read.GetOpenOrders,
                read.GetOrderHistory,
                read.GetPositions,
            ),
        ):
            return await read.read(req)
        return await market.read(req)
