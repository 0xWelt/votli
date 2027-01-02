"""Aster V3 binds a public catalog and account capabilities to each product."""

from typing import TYPE_CHECKING

from pydantic import computed_field

from votli.core import models as m
from votli.core.capabilities import Features as BaseFeatures
from votli.core.capabilities import require_feature
from votli.core.errors import UnsupportedError
from votli.core.exchange import Module, Operation, Registry, Subscription
from votli.core.transport import Network
from votli.exchanges.aster import (
    amend,
    batch,
    bills,
    cancel,
    client,
    history,
    market,
    read,
    streams,
    trade,
    trigger,
)
from votli.exchanges.aster.auth import Auth
from votli.products.market.catalog import catalog_snapshot
from votli.products.native import Native, Send


if TYPE_CHECKING:
    from collections.abc import AsyncGenerator, Callable

    from votli.core.values import Row

OPERATIONS: Registry = {'market': {'get_instrument': m.GetInstrument}}


class MarketFeatures(BaseFeatures):
    network: str = 'mainnet'
    api_version: int = 3
    native_unit: str = 'base'
    book_depths: tuple[int, ...] = market.DEPTHS
    candle_window: bool = True
    candle_intervals: tuple[str, ...] = market.INTERVALS
    candle_limit: int = 1500
    funding_history_limit: int = 0
    recent_trades_limit: int = 1000


class Features(MarketFeatures):
    signature: str = 'external_eip712'
    nonce_unit: str = 'microsecond'
    account_scope: str = 'user_and_signer'
    batch_limit: int = 5
    amend_batch_limit: int = 5
    cancel_limit: int = 10
    cancel_all_kinds: tuple[str, ...] = ('all',)
    order_client_lookup: bool = True
    unit_required_for_quantity: bool = True
    market_order: bool = True
    limit_order: bool = True
    market_buy_units: tuple[str, ...] = ('base',)
    market_sell_units: tuple[str, ...] = ('base',)
    time_in_force: tuple[str, ...] = ('gtc', 'ioc', 'gtx', 'hidden')
    position_sides: tuple[str, ...] = ('long', 'short', 'both')
    reduce_only_one_way: bool = True
    trigger_direction: str | None = None
    trigger_order_types: tuple[str, ...] = ()
    trigger_price_types: tuple[str, ...] = ()
    trigger_close_modes: tuple[str, ...] = ()
    trigger_full_position: bool = False
    trailing_scope: str | None = None
    trailing_callbacks: tuple[str, ...] = ()
    trailing_trigger_types: tuple[str, ...] = ()
    trailing_activation_required: bool = False

    bill_limit: int = bills.MAX_LIMIT
    bill_filters: tuple[str, ...] = ('symbol', 'bill_type', 'page')
    bill_page_ceiling: int | None = bills.MAX_OFFSET

    @computed_field
    @property
    def position_side_required(self) -> bool:
        return bool(self.position_sides)

    def execution(self, model: type[m.Write]) -> m.Execution:
        kind = super().execution(model)
        return 'single_or_batch' if model is trade.CancelOrder and self.cancel_limit > 1 else kind

    def visible(self, model: type[m.Request], field: str) -> bool:
        if model is trade.CancelOrder and field == 'order_ids':
            return self.cancel_limit > 1 and self.supports(model)
        if model is bills.GetBills and field in ('asset', 'symbol', 'bill_type', 'page'):
            return field in self.bill_filters and self.supports(model)
        if not self.position_sides and field in ('position_side', 'reduce_only'):
            return False
        return super().visible(model, field)


class Market(Module['Aster']):
    _registry = OPERATIONS

    async def get_instrument(self, symbol: str) -> market.Instrument:
        self._exchange.capabilities.require(m.GetInstrument)
        with self._exchange.scope():
            return await market.instrument(symbol, product=self._exchange.product)

    get_instruments = Operation(m.GetInstruments)
    get_order_book = Operation(m.GetOrderBook)
    watch_order_book = Subscription(m.WatchOrderBook)
    get_ticker = Operation(m.GetTicker)
    watch_ticker = Subscription(m.WatchTicker)
    get_recent_trades = Operation(m.GetRecentTrades)
    watch_trades = Subscription(m.WatchTrades)
    watch_liquidations = Subscription(m.WatchLiquidations)
    get_candles = Operation(m.GetCandles)
    watch_candles = Subscription(m.WatchCandles)
    get_funding_rate = Operation(m.GetFundingRate)
    get_funding_rate_history = Operation(m.GetFundingRateHistory)
    get_mark_price = Operation(m.GetMarkPrice)
    watch_mark_price = Subscription(m.WatchMarkPrice)
    watch_index_price = Subscription(m.WatchIndexPrice)
    watch_funding_rate = Subscription(m.WatchFundingRate)
    get_index_price = Operation(m.GetIndexPrice)


class Account(Module):
    _registry = OPERATIONS
    get_balance = Operation(read.GetBalance)
    get_fee_rates = Operation(read.GetFeeRates)
    get_bills = Operation(bills.GetBills)
    get_positions = Operation(read.GetPositions)
    get_position_mode = Operation(read.GetPositionMode)


class Trade(Module):
    _registry = OPERATIONS
    get_order = Operation(read.GetOrder)
    get_order_history = Operation(history.GetOrderHistory)
    get_open_orders = Operation(read.GetOpenOrders)
    get_fills = Operation(read.GetFills)
    get_fill_history = Operation(history.GetFillHistory)
    place_order = Operation(trade.PlaceOrder)
    place_trigger_order = Operation(trigger.PlaceTriggerOrder)
    place_trailing_stop = Operation(trigger.PlaceTrailingStop)
    place_batch_orders = Operation(batch.PlaceBatchOrders)
    amend_order = Operation(amend.AmendOrder)
    amend_batch_orders = Operation(amend.AmendBatchOrders)
    cancel_order = Operation(trade.CancelOrder)
    cancel_all_orders = Operation(cancel.CancelAllOrders)


MARKET = frozenset(
    {
        m.GetInstrument,
        m.GetInstruments,
        m.GetOrderBook,
        m.WatchOrderBook,
        m.GetTicker,
        m.WatchTicker,
        m.GetRecentTrades,
        m.WatchTrades,
        m.GetCandles,
        m.WatchCandles,
    }
)
PERP_MARKET = MARKET | {
    m.WatchLiquidations,
    m.WatchMarkPrice,
    m.WatchIndexPrice,
    m.WatchFundingRate,
    m.GetFundingRate,
    m.GetFundingRateHistory,
    m.GetMarkPrice,
    m.GetIndexPrice,
}
CASH = MARKET | {
    read.GetBalance,
    read.GetFeeRates,
    bills.GetBills,
    read.GetOrder,
    history.GetOrderHistory,
    read.GetOpenOrders,
    read.GetFills,
    history.GetFillHistory,
    trade.PlaceOrder,
    trade.CancelOrder,
    cancel.CancelAllOrders,
}
PERP = (
    CASH
    | PERP_MARKET
    | {
        trigger.PlaceTriggerOrder,
        trigger.PlaceTrailingStop,
        batch.PlaceBatchOrders,
        amend.AmendOrder,
        amend.AmendBatchOrders,
        read.GetPositions,
        read.GetPositionMode,
    }
)


class Aster(Native):
    name = 'aster'
    network_scope = Network(frozenset({client.host(cash=False)}), streams=(streams.FUTURES,))
    product = 'usdt_perpetual'
    operations = OPERATIONS
    capabilities: MarketFeatures = Features(
        operations=PERP,
        stream_symbol_limit=32,
        stream_depths=streams.DEPTHS,
        stream_intervals=market.INTERVALS,
        stream_views=streams.PERP_VIEWS,
        liquidation_scope='symbols',
        funding_history_window=True,
        funding_history_limit=market.FUNDING_LIMIT,
        trigger_direction='explicit',
        trigger_order_types=('limit', 'market'),
        trigger_price_types=('last', 'mark'),
        trigger_close_modes=('hedge', 'one-way'),
        trigger_full_position=True,
        trailing_scope='quantity',
        trailing_callbacks=('pct',),
        trailing_trigger_types=('last', 'mark'),
    )

    def __init__(self, *, sink: Callable[[Row], None] | None = None):
        super().__init__(sink=sink)
        self.market = Market(self)
        self.account = Account(self)
        self.trade = Trade(self)

    @property
    def cash(self) -> bool:
        return self.product == 'spot'

    async def _prepare(self, req: m.Write) -> Row:
        if isinstance(req, amend.Request):
            return await amend.prepare(req)
        if isinstance(req, trigger.Request):
            return await trigger.prepare(req)
        if isinstance(req, batch.PlaceBatchOrders):
            return await batch.prepare(req)
        if isinstance(req, cancel.CancelAllOrders) or (
            isinstance(req, trade.CancelOrder) and req.order_ids
        ):
            return await cancel.prepare(req, cash=self.cash)
        if isinstance(req, (trade.PlaceOrder, trade.CancelOrder)):
            return await trade.prepare(req, cash=self.cash)
        return await super()._prepare(req)

    async def _authorize(self, req: m.Write, plan: Row) -> Send:
        if isinstance(req, amend.Request):
            return await amend.authorize(req, plan)
        if isinstance(req, trigger.Request):
            return await trigger.authorize(req, plan)
        if isinstance(req, batch.PlaceBatchOrders):
            return await batch.authorize(req, plan)
        if isinstance(req, cancel.CancelAllOrders) or (
            isinstance(req, trade.CancelOrder) and req.order_ids
        ):
            return await cancel.authorize(req, cash=self.cash)
        if isinstance(req, (trade.PlaceOrder, trade.CancelOrder)):
            return trade.authorize(req, plan, cash=self.cash)
        return await super()._authorize(req, plan)

    def _stream(self, request: m.Watch) -> AsyncGenerator[Row]:
        if self.pool is not None and isinstance(request, m.PublicWatch):
            feed = self.pool.feed(streams.SPOT if self.cash else streams.FUTURES)
            if isinstance(request, m.WatchTrades):
                return streams.trades(feed, request, product=self.product)
            if isinstance(request, streams.Reference):
                return streams.references(feed, request, product=self.product)
            if isinstance(request, m.WatchTicker):
                return streams.tickers(feed, request, product=self.product)
            if isinstance(request, m.WatchOrderBook):
                return streams.books(feed, request, product=self.product)
            if isinstance(request, m.WatchCandles):
                return streams.candles(feed, request, product=self.product)
        if self.pool is not None and isinstance(request, m.WatchLiquidations):
            return streams.liquidations(
                self.pool.feed(streams.FUTURES), request, product=self.product
            )
        raise UnsupportedError(request.operation, capability=request.operation)

    def _validate_request(self, request: m.Request) -> m.Request:
        if isinstance(request, m.WatchLiquidations):
            self.capabilities.check_liquidations(request)
        if isinstance(request, m.WatchCandles):
            require_feature(
                request.interval in self.capabilities.stream_intervals, 'candle_interval'
            )
        if isinstance(request, m.WatchOrderBook):
            require_feature(request.limit in self.capabilities.stream_depths, 'stream_depths')
        if isinstance(request, bills.GetBills):
            request.check(cash=self.cash)
        if (
            not self.cash
            and isinstance(request, history.GetFillHistory)
            and request.order_id is not None
            and (request.from_id is not None or request.start_time is not None)
        ):
            raise ValueError('A futures order ID overrides the other fill filters')
        return request

    async def _read(self, req: m.Request) -> Row:
        if isinstance(req, bills.GetBills):
            return await bills.fetch(req, cash=self.cash)
        if isinstance(req, history.GetFillHistory):
            return await history.fills(req, cash=self.cash)
        if isinstance(req, history.GetOrderHistory):
            return await history.orders(req, cash=self.cash)
        if isinstance(req, Auth):
            return await read.read(req, cash=self.cash)
        return await self._market(req)

    async def _market(self, req: m.Request) -> Row:
        if isinstance(req, m.GetInstruments):
            items, unavailable, other = await market.universe(product=self.product)
            data = [
                market.parse(item, product=self.product).model_dump(mode='json')
                for item in items
                if (
                    not req.base
                    or market.token(item.get('baseAsset')).casefold() == req.base.casefold()
                )
                and (
                    not req.search
                    or req.search.casefold() in market.token(item.get('symbol')).casefold()
                )
            ]
            return catalog_snapshot(data, len(items), unavailable=unavailable, product=other)
        if not isinstance(req, m.Symbol):
            raise TypeError('Expected a validated market request')
        spec = await self.market.get_instrument(req.symbol)
        if isinstance(req, m.GetInstrument):
            return spec.model_dump(mode='json')
        return (await market.read(req, spec, cash=self.cash)) | {'quantityUnit': 'base'}


class AsterUSDC(Aster):
    product = 'usdc_perpetual'
    capabilities = MarketFeatures(
        operations=PERP_MARKET,
        stream_symbol_limit=32,
        stream_depths=streams.DEPTHS,
        stream_intervals=market.INTERVALS,
        stream_views=streams.PERP_VIEWS,
        liquidation_scope='symbols',
        funding_history_window=True,
        funding_history_limit=market.FUNDING_LIMIT,
    )


class AsterSpot(Aster):
    product = 'spot'
    network_scope = Network(frozenset({client.host(cash=True)}), streams=(streams.SPOT,))
    capabilities = Features(
        operations=CASH,
        stream_views=streams.BOOK_VIEW,
        stream_symbol_limit=32,
        stream_depths=streams.DEPTHS,
        stream_intervals=market.INTERVALS,
        cancel_limit=1,
        batch_limit=0,
        amend_batch_limit=0,
        bill_filters=('asset', 'bill_type'),
        bill_page_ceiling=None,
        position_sides=(),
        reduce_only_one_way=False,
        market_buy_units=('base', 'quote'),
    )
