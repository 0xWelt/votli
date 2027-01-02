"""Native Kalshi prediction contracts."""

from typing import TYPE_CHECKING

from votli.core import models as m
from votli.core.capabilities import Features as BaseFeatures
from votli.core.exchange import Module, Operation, Registry, Subscription
from votli.core.transport import Network
from votli.exchanges.kalshi import (
    batch,
    candles,
    client,
    market,
    queue,
    read,
    schedule,
    streams,
    trade,
)
from votli.products import prediction


if TYPE_CHECKING:
    from collections.abc import AsyncGenerator, Callable

    from votli.core.values import Row
    from votli.products.native import Send


OPERATIONS: Registry = {'market': {'get_instrument': m.GetInstrument}}


class Features(BaseFeatures):
    market_id: str = 'ticker'
    native_unit: str = 'contract'
    price_unit: str = 'USD'
    book_sides: tuple[str, ...] = ('yes_bids', 'no_bids')
    ws_book_sides: tuple[str, ...] = ('yes_bids', 'yes_asks')
    book_limit: int = 100
    page_limit: int = 1000
    event_page_limit: int = 200
    authentication: tuple[str, ...] = ('ed25519', 'rsa_pss_sha256')
    account_scope: str = 'direct'
    subaccount_required: bool = True
    historical_data: bool = True
    time_in_force: tuple[str, ...] = tuple(trade.TIMES)
    price_basis: str = 'YES'
    candle_period_minutes: tuple[int, ...] = candles.PERIODS
    candle_max_periods: int = candles.MAX_SPAN
    order_sides: tuple[str, ...] = ('bid', 'ask')
    self_trade_prevention: tuple[str, ...] = ('taker_at_cross', 'maker')
    reduce_only: bool = True
    post_only: bool = True
    expiration: bool = True
    unit_required_for_quantity: bool = True
    market_order: bool = False
    limit_order: bool = True
    cancel_on_pause: bool = True
    cancel_limit: int | None = None
    batch_limit: int | None = None
    batch_limit_by_account: bool = True


class Market(Module['Kalshi']):
    _registry = OPERATIONS

    async def get_instrument(self, symbol: str) -> market.Instrument:
        self._exchange.capabilities.require(m.GetInstrument)
        with self._exchange.scope():
            return market.instrument(await market.resolve(symbol))

    get_events = Operation(market.GetEvents)
    get_event = Operation(prediction.GetEvent)
    get_instruments = Operation(market.GetInstruments)
    get_order_book = Operation(m.GetOrderBook)
    watch_order_book = Subscription(m.WatchOrderBook)
    get_ticker = Operation(m.GetTicker)
    watch_ticker = Subscription(m.WatchTicker)
    watch_open_interest = Subscription(m.WatchOpenInterest)
    get_open_interest = Operation(m.GetOpenInterest)
    get_candles = Operation(candles.GetCandles)
    get_trading_schedule = Operation(schedule.GetTradingSchedule)
    get_recent_trades = Operation(market.GetRecentTrades)
    watch_trades = Subscription(m.WatchTrades)
    get_resolution = Operation(market.GetResolution)


class Account(Module):
    _registry = OPERATIONS
    get_balance = Operation(read.GetBalance)
    get_permissions = Operation(read.GetPermissions)
    get_positions = Operation(read.GetPositions)
    get_position_history = Operation(read.GetPositionHistory)
    get_settlements = Operation(read.GetSettlements)


class Trade(Module):
    _registry = OPERATIONS
    place_order = Operation(trade.PlaceOrder)
    place_batch_orders = Operation(batch.PlaceBatchOrders)
    amend_order = Operation(trade.AmendOrder)
    decrease_order = Operation(trade.DecreaseOrder)
    cancel_order = Operation(trade.CancelOrder)
    get_order = Operation(read.GetOrder)
    get_order_queue_position = Operation(queue.GetOrderQueuePosition)
    get_order_queue_positions = Operation(queue.GetOrderQueuePositions)
    get_open_orders = Operation(read.GetOpenOrders)
    get_order_history = Operation(read.GetOrderHistory)
    get_fills = Operation(read.GetFills)
    get_fill_history = Operation(read.GetFillHistory)


class Kalshi(prediction.Prediction):
    name = 'kalshi'
    network_scope = Network(
        frozenset({client.HOST, trade.HOST}), account=name, scoped_streams=(streams.MARKET,)
    )
    operations = OPERATIONS
    capabilities = Features(
        operations=frozenset(v for group in OPERATIONS.values() for v in group.values()),
        public_reads=frozenset(
            v for v in OPERATIONS['market'].values() if not issubclass(v, m.Watch)
        ),
        stream_symbol_limit=32,
    )

    def __init__(self, *, sink: Callable[[Row], None] | None = None):
        super().__init__(sink=sink)
        self.market = Market(self)
        self.account = Account(self)
        self.trade = Trade(self)

    def _stream(self, request: m.Watch) -> AsyncGenerator[Row]:
        if self.pool is not None and isinstance(request, (m.WatchTicker, m.WatchOpenInterest)):
            return streams.tickers(self.pool, request)
        if self.pool is not None and isinstance(request, m.WatchTrades):
            return streams.trades(self.pool, request)
        if self.pool is not None and isinstance(request, m.WatchOrderBook):
            return streams.books(self.pool, request)
        return super()._stream(request)

    async def _prepare(self, req: m.Write) -> Row:
        if isinstance(req, trade.CancelOrder) and req.order_ids:
            return await batch.prepare_cancel(req)
        if isinstance(req, batch.PlaceBatchOrders):
            return await batch.prepare(req)
        if isinstance(req, trade.Action):
            return await trade.prepare(req)
        return await super()._prepare(req)

    async def _authorize(self, req: m.Write, plan: Row) -> Send:
        if isinstance(req, trade.CancelOrder) and req.order_ids:
            return await batch.cancel(req, plan)
        if isinstance(req, batch.PlaceBatchOrders):
            return await batch.place(req, plan)
        if isinstance(req, trade.Action):
            return await trade.authorize(req, plan)
        return await super()._authorize(req, plan)

    async def _read(self, req: m.Request) -> Row:
        if isinstance(req, schedule.GetTradingSchedule):
            return await schedule.schedule()
        if isinstance(req, candles.GetCandles):
            return await candles.history(req)
        if isinstance(req, queue.GetOrderQueuePosition):
            return await queue.single(req)
        if isinstance(req, queue.GetOrderQueuePositions):
            return await queue.listing(req)
        if isinstance(req, (read.Account, read.GetPermissions)):
            return await read.read(req)
        return await market.read(req)
