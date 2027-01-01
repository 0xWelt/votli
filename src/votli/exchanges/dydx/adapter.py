"""dYdX Chain perpetuals. The production Indexer serves read-only observations."""

from typing import TYPE_CHECKING

from votli.core import models as m
from votli.core.capabilities import Features as BaseFeatures
from votli.core.exchange import Module, Operation, Registry
from votli.core.transport import Network
from votli.exchanges.dydx import history, indexer, market, node, read, sign, trade
from votli.products.native import Native, Send


if TYPE_CHECKING:
    from collections.abc import Callable

    from votli.core.values import Row


OPERATIONS: Registry = {'market': {'get_instrument': m.GetInstrument}}


class Features(BaseFeatures):
    network: str = node.CHAIN
    indexer_host: str = indexer.HOST
    node_host: str = node.HOST
    native_unit: str = 'base'
    account_scope: str = 'address_and_subaccount'
    order_client_lookup: bool = True
    signature: str = 'cosmos_direct'
    order_flags: tuple[int, ...] = (0, trade.CONDITIONAL, 64)
    conditional_order_flag: int = trade.CONDITIONAL
    trigger_order_types: tuple[str, ...] = ('market', 'limit')
    trigger_price_types: tuple[str, ...] = ('native',)
    trigger_close_modes: tuple[str, ...] = ('one-way',)
    trigger_direction: str = 'explicit'
    trigger_market_price_required: bool = True
    reduce_only: bool = True
    reduce_only_time_in_force: tuple[str, ...] = ('ioc',)
    limit_order: bool = True
    market_order: bool = False
    time_in_force: tuple[str, ...] = ('native', 'ioc', 'post-only')
    short_block_window: int = trade.SHORT_WINDOW
    stateful_window_days: int = trade.LONG_WINDOW_DAYS
    unit_required_for_quantity: bool = True
    book_limit: int = 100
    candle_window: bool = True
    candle_intervals: tuple[str, ...] = tuple(market.INTERVALS)
    candle_limit: int = 1000
    funding_history_limit: int = market.FUNDING_LIMIT
    recent_trades_limit: int = 1000


class Market(Module['Dydx']):
    _registry = OPERATIONS

    async def get_instrument(self, symbol: str) -> market.Instrument:
        self._exchange.capabilities.require(m.GetInstrument)
        with self._exchange.scope():
            spec, _ = await market.instrument(symbol)
            return spec

    get_instruments = Operation(m.GetInstruments)
    get_ticker = Operation(m.GetTicker)
    get_order_book = Operation(m.GetOrderBook)
    get_recent_trades = Operation(m.GetRecentTrades)
    get_candles = Operation(m.GetCandles)
    get_funding_rate = Operation(market.GetFundingRate)
    get_funding_rate_history = Operation(m.GetFundingRateHistory)
    get_open_interest = Operation(m.GetOpenInterest)
    get_chain_head = Operation(node.GetChainHead)


class Account(Module):
    _registry = OPERATIONS
    get_balance = Operation(read.GetBalance)
    get_positions = Operation(read.GetPositions)
    get_position_history = Operation(history.GetPositionHistory)
    get_funding_payments = Operation(history.GetFundingPayments)


class Trade(Module):
    _registry = OPERATIONS
    get_order = Operation(read.GetOrder)
    get_open_orders = Operation(read.GetOpenOrders)
    get_fills = Operation(read.GetFills)
    get_fill_history = Operation(history.GetFillHistory)
    get_transaction = Operation(node.GetTransaction)
    place_order = Operation(trade.PlaceOrder)
    place_trigger_order = Operation(trade.PlaceTriggerOrder)
    cancel_order = Operation(trade.CancelOrder)


MARKET = frozenset(
    {
        m.GetInstrument,
        m.GetInstruments,
        m.GetTicker,
        m.GetOrderBook,
        m.GetRecentTrades,
        m.GetCandles,
        market.GetFundingRate,
        m.GetFundingRateHistory,
        m.GetOpenInterest,
    }
)


READS = MARKET | {
    node.GetChainHead,
    node.GetTransaction,
    read.GetBalance,
    read.GetPositions,
    history.GetPositionHistory,
    history.GetFundingPayments,
    read.GetOrder,
    read.GetOpenOrders,
    read.GetFills,
    history.GetFillHistory,
}


class Dydx(Native):
    name = 'dydx'
    network_scope = Network(frozenset({indexer.HOST, node.HOST}))
    product = 'usdc_perpetual'
    operations = OPERATIONS
    capabilities = Features(
        operations=READS | {trade.PlaceOrder, trade.CancelOrder, trade.PlaceTriggerOrder},
        public_reads=READS,
        funding_history_window=True,
    )

    def __init__(self, *, sink: Callable[[Row], None] | None = None):
        super().__init__(sink=sink)
        self.market = Market(self)
        self.account = Account(self)
        self.trade = Trade(self)

    async def _prepare(self, req: m.Write) -> Row:
        if isinstance(req, trade.Action):
            return await trade.prepare(req)
        return await super()._prepare(req)

    async def _authorize(self, req: m.Write, plan: Row) -> Send:
        if isinstance(req, trade.Action):
            return await sign.authorize(req, plan)
        return await super()._authorize(req, plan)

    async def _read(self, req: m.Request) -> Row:
        if isinstance(req, history.GetFundingPayments):
            return await history.funding(req)
        if isinstance(req, history.GetPositionHistory):
            return await history.positions(req)
        if isinstance(req, history.GetFillHistory):
            return await history.fills(req)
        if isinstance(req, node.GetChainHead):
            return await node.latest()
        if isinstance(req, node.GetTransaction):
            return await node.transaction(req)
        return await self._indexer(req)

    @staticmethod
    async def _indexer(req: m.Request) -> Row:
        if isinstance(req, (read.GetBalance, read.GetPositions)):
            return (await read.account(req)) | req.scope
        if isinstance(req, (read.GetOrder, read.GetOpenOrders, read.GetFills)):
            return (
                (await read.orders(req))
                | req.scope
                | {'instId': req.symbol, 'quantityUnit': 'base'}
            )
        if isinstance(req, m.GetInstruments):
            return await market.catalog(req)
        if isinstance(req, m.Symbol):
            report = await market.read(req)
            if not isinstance(req, m.GetInstrument):
                report['quantityUnit'] = 'base'
            return report
        raise TypeError('Unexpected market query')
