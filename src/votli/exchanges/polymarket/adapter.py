"""Native Polymarket prediction contracts."""

from typing import TYPE_CHECKING

from votli.core import models as m
from votli.core.capabilities import Features as BaseFeatures
from votli.core.exchange import Module, Operation, Registry, Subscription
from votli.core.transport import Network
from votli.exchanges.polymarket import (
    approval,
    batch,
    client,
    data,
    history,
    market,
    order,
    prices,
    read,
    streams,
    trade,
    wallet,
)
from votli.products import prediction


if TYPE_CHECKING:
    from collections.abc import AsyncGenerator, Callable

    from votli.core.values import Row
    from votli.products.native import Send


OPERATIONS: Registry = {'market': {'get_instrument': m.GetInstrument}}


class Features(BaseFeatures):
    market_id: str = 'gamma'
    outcome_id: str = 'decimal_asset_id'
    protocols: tuple[str, ...] = ('v1', 'v2')
    native_unit: str = 'share'
    page_limit: int = 100
    position_limit: int = 1000
    price_history_limit: int = prices.LIMIT
    signature_types: tuple[int, ...] = (0, 1, 2, 3)
    authentication: str = 'clob_l2'
    signature: str = 'external_eip712'
    time_in_force: tuple[str, ...] = ('gtc', 'gtd', 'fak', 'fok')
    limit_order: bool = True
    market_order: bool = True
    market_buy_unit: str = 'quote'
    unit_required_for_quantity: bool = True
    post_only: bool = True
    expiration_lead_seconds: int = 180
    wallet_approval: bool = False
    cancel_limit: int = order.CANCEL_LIMIT
    batch_limit: int = batch.MAX_ORDERS
    batch_outcomes: bool = True


class Market(Module['Polymarket']):
    _registry = OPERATIONS

    async def get_instrument(self, symbol: str) -> market.Instrument:
        self._exchange.capabilities.require(m.GetInstrument)
        with self._exchange.scope():
            return await market.resolve(symbol)

    get_recent_trades = Operation(data.GetRecentTrades)
    watch_trades = Subscription(streams.WatchTrades)
    get_price_history = Operation(prices.GetPriceHistory)
    get_open_interest = Operation(m.GetOpenInterest)
    get_events = Operation(market.GetEvents)
    get_event = Operation(prediction.GetEvent)
    get_instruments = Operation(market.GetInstruments)
    get_order_book = Operation(market.GetOrderBook)
    watch_order_book = Subscription(streams.WatchOrderBook)
    get_ticker = Operation(market.GetTicker)
    watch_ticker = Subscription(streams.WatchTicker)
    get_resolution = Operation(prediction.GetResolution)


class Account(Module):
    _registry = OPERATIONS
    get_positions = Operation(data.GetPositions)
    get_positions_snapshot = Operation(wallet.GetPositionsSnapshot)
    get_redemptions = Operation(wallet.GetRedemptions)
    get_permissions = Operation(read.GetPermissions)
    get_balance = Operation(read.GetBalance)
    check_approval = Operation(approval.CheckApproval)


class Trade(Module):
    _registry = OPERATIONS
    place_order = Operation(order.PlaceOrder)
    place_batch_orders = Operation(batch.PlaceBatchOrders)
    cancel_order = Operation(order.CancelOrder)
    get_order = Operation(read.GetOrder)
    get_open_orders = Operation(read.GetOpenOrders)
    get_fills = Operation(read.GetFills)
    get_fill_history = Operation(history.GetFillHistory)


class Polymarket(prediction.Prediction):
    name = 'polymarket'
    network_scope = Network(
        frozenset({client.GAMMA, client.CLOB, data.HOST, trade.SITE}),
        account=name,
        streams=(streams.PUBLIC,),
    )
    operations = OPERATIONS
    capabilities = Features(
        operations=frozenset(v for group in OPERATIONS.values() for v in group.values()),
        public_reads=frozenset(OPERATIONS['market'].values())
        | {
            data.GetPositions,
            wallet.GetPositionsSnapshot,
            wallet.GetRedemptions,
            approval.CheckApproval,
        },
    )

    def __init__(self, *, sink: Callable[[Row], None] | None = None):
        super().__init__(sink=sink)
        self.market = Market(self)
        self.account = Account(self)
        self.trade = Trade(self)

    def _stream(self, request: m.Watch) -> AsyncGenerator[Row]:
        if self.pool is not None and isinstance(request, streams.WatchOrderBook):
            return streams.books(self.pool.feed(streams.PUBLIC), request)
        if self.pool is not None and isinstance(
            request, (streams.WatchTrades, streams.WatchTicker)
        ):
            return streams.events(self.pool.feed(streams.PUBLIC), request)
        return super()._stream(request)

    async def _prepare(self, req: m.Write) -> Row:
        if isinstance(req, (order.PlaceOrder, order.CancelOrder)):
            return await trade.prepare(req)
        if isinstance(req, batch.PlaceBatchOrders):
            return await batch.prepare(req)
        return await super()._prepare(req)

    async def _authorize(self, req: m.Write, plan: Row) -> Send:
        if isinstance(req, (order.PlaceOrder, order.CancelOrder)):
            return await trade.authorize(req, plan)
        if isinstance(req, batch.PlaceBatchOrders):
            return await batch.authorize(req, plan)
        return await super()._authorize(req, plan)

    async def _read(self, req: m.Request) -> Row:
        if isinstance(req, approval.CheckApproval):
            return await approval.inspect(req)
        if isinstance(req, wallet.GetRedemptions):
            return await wallet.redemptions(req)
        if isinstance(req, wallet.GetPositionsSnapshot):
            return await wallet.snapshot(req)
        if isinstance(req, data.Page):
            return await data.read(req)
        if isinstance(req, read.Auth):
            return await (
                history.fills(req) if isinstance(req, history.GetFillHistory) else read.read(req)
            )
        return await self._market(req)

    @staticmethod
    async def _market(req: m.Request) -> Row:
        if isinstance(req, m.GetOpenInterest):
            return await data.interest(req)
        if isinstance(req, prices.GetPriceHistory):
            return await prices.history(req)
        return await market.read(req)
