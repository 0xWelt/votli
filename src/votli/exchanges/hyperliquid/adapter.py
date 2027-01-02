"""Hyperliquid native mainnet markets."""

from dataclasses import replace
from typing import TYPE_CHECKING

from votli.core import models as m
from votli.core.capabilities import Features as BaseFeatures
from votli.core.capabilities import require_feature
from votli.core.exchange import Module, Operation, Registry, Subscription
from votli.exchanges.hyperliquid import (
    amend,
    bars,
    batch,
    history,
    ledger,
    market,
    read,
    streams,
    trade,
    trigger,
)
from votli.exchanges.hyperliquid.client import NETWORK
from votli.products.market.catalog import catalog_snapshot
from votli.products.native import Native, Send


if TYPE_CHECKING:
    from collections.abc import AsyncGenerator, Callable

    from votli.core.values import Row


OPERATIONS: Registry = {'market': {'get_instrument': m.GetInstrument}}


class Features(BaseFeatures):
    network: str = 'mainnet'
    account_scope: str = 'address'
    order_window: int = history.ORDER_WINDOW
    fill_window: int = 2000
    fill_history_window: int = history.FILL_RETENTION
    native_unit: str = 'base'
    book_limit: int = market.BOOK_DEPTH
    candle_window: bool = True
    candle_intervals: tuple[str, ...] = tuple(bars.INTERVALS)
    candle_limit: int = bars.CANDLE_LIMIT
    funding_history_limit: int = 0
    signature: str = 'external_l1'
    unit_required_for_quantity: bool = True
    time_in_force: tuple[str, ...] = ('gtc', 'ioc', 'alo')
    limit_order: bool = True
    market_order: bool = False
    reduce_only: bool = False
    order_client_lookup: bool = True
    cancel_limit: int | None = None
    batch_limit: int | None = None
    amend_batch_limit: int | None = None
    amend_replaces_order: bool = True
    amend_quantity: str = 'remaining'
    amend_time_in_force: tuple[str, ...] = ('alo',)
    amend_requires_new_client_id: bool = True
    trigger_order_types: tuple[str, ...] = ()
    trigger_price_types: tuple[str, ...] = ()
    trigger_direction: str | None = None
    trigger_close_modes: tuple[str, ...] = ()
    trigger_reduce_only: bool = False
    trigger_market_price_required: bool = False

    def visible(self, model: type[m.Request], field: str) -> bool:
        if field == 'reduce_only':
            return self.reduce_only and self.supports(model)
        return super().visible(model, field)


class Market(Module['Hyperliquid']):
    _registry = OPERATIONS

    async def get_instrument(self, symbol: str) -> market.Instrument:
        self._exchange.capabilities.require(m.GetInstrument)
        with self._exchange.scope():
            return market.resolve(await market.instruments(cash=self._exchange.cash), symbol)

    get_instruments = Operation(market.GetInstruments)
    get_order_book = Operation(m.GetOrderBook)
    watch_order_book = Subscription(m.WatchOrderBook)
    get_ticker = Operation(m.GetTicker)
    watch_trades = Subscription(m.WatchTrades)
    watch_ticker = Subscription(m.WatchTicker)
    watch_mark_price = Subscription(m.WatchMarkPrice)
    watch_funding_rate = Subscription(m.WatchFundingRate)
    watch_open_interest = Subscription(m.WatchOpenInterest)
    get_candles = Operation(m.GetCandles)
    watch_candles = Subscription(m.WatchCandles)
    get_mark_price = Operation(m.GetMarkPrice)
    get_funding_rate = Operation(market.GetFundingRate)
    get_funding_rate_history = Operation(m.GetFundingRateHistory)
    get_open_interest = Operation(m.GetOpenInterest)


class Account(Module):
    _registry = OPERATIONS
    get_balance = Operation(read.GetBalance)
    get_fee_rates = Operation(read.GetFeeRates)
    get_positions = Operation(read.GetPositions)
    get_funding_payments = Operation(ledger.GetFundingPayments)
    get_non_funding_ledger_updates = Operation(ledger.GetNonFundingLedgerUpdates)


class Trade(Module):
    _registry = OPERATIONS
    get_order = Operation(read.GetOrder)
    get_order_history = Operation(history.GetOrderHistory)
    get_open_orders = Operation(read.GetOpenOrders)
    get_fills = Operation(read.GetFills)
    get_fill_history = Operation(history.GetFillHistory)
    place_order = Operation(trade.PlaceOrder)
    place_trigger_order = Operation(trigger.PlaceTriggerOrder)
    place_batch_orders = Operation(batch.PlaceBatchOrders)
    cancel_order = Operation(batch.CancelOrder)
    amend_order = Operation(amend.AmendOrder)
    amend_batch_orders = Operation(amend.AmendBatchOrders)


SHARED = frozenset(
    {
        m.GetInstrument,
        market.GetInstruments,
        m.GetOrderBook,
        m.WatchOrderBook,
        m.GetTicker,
        m.WatchTrades,
        m.WatchTicker,
        m.WatchMarkPrice,
        m.GetCandles,
        m.WatchCandles,
        m.GetMarkPrice,
        read.GetBalance,
        read.GetFeeRates,
        read.GetOrder,
        history.GetOrderHistory,
        history.GetFillHistory,
        ledger.GetNonFundingLedgerUpdates,
        read.GetOpenOrders,
        read.GetFills,
    }
)


WRITES = frozenset(
    {
        trade.PlaceOrder,
        batch.PlaceBatchOrders,
        batch.CancelOrder,
        amend.AmendOrder,
        amend.AmendBatchOrders,
    }
)
PERP = SHARED | {
    market.GetFundingRate,
    m.GetFundingRateHistory,
    m.GetOpenInterest,
    m.WatchOpenInterest,
    m.WatchFundingRate,
    read.GetPositions,
    ledger.GetFundingPayments,
}


class Hyperliquid(Native):
    name = 'hyperliquid'
    network_scope = replace(NETWORK, streams=(streams.PUBLIC,))
    product = 'usdc_perpetual'
    operations = OPERATIONS
    capabilities = Features(
        operations=PERP | WRITES | {trigger.PlaceTriggerOrder},
        trigger_order_types=('market', 'limit'),
        trigger_price_types=('mark',),
        trigger_direction='explicit',
        trigger_close_modes=('one-way',),
        trigger_reduce_only=True,
        trigger_market_price_required=True,
        public_reads=PERP,
        stream_depths=streams.DEPTHS,
        stream_intervals=tuple(bars.INTERVALS),
        stream_views=streams.VIEWS,
        reduce_only=True,
        funding_history_limit=bars.FUNDING_PAGE,
        funding_history_window=True,
    )

    def __init__(self, *, sink: Callable[[Row], None] | None = None):
        super().__init__(sink=sink)
        self.market = Market(self)
        self.account = Account(self)
        self.trade = Trade(self)

    @property
    def cash(self) -> bool:
        return self.product == 'spot'

    def _validate_request(self, request: m.Request) -> m.Request:
        if isinstance(request, m.WatchOrderBook):
            require_feature(request.limit in self.capabilities.stream_depths, 'stream_depths')
        if isinstance(request, m.WatchCandles):
            require_feature(
                request.interval in self.capabilities.stream_intervals, 'candle_interval'
            )
        if isinstance(request, m.GetFundingRateHistory):
            require_feature(
                request.limit <= self.capabilities.funding_history_limit, 'funding_history_limit'
            )
        if isinstance(request, m.GetCandles):
            require_feature(
                request.interval in self.capabilities.candle_intervals, 'candle_interval'
            )
            require_feature(request.limit <= self.capabilities.candle_limit, 'candle_limit')
        return request

    def _stream(self, request: m.Watch) -> AsyncGenerator[Row]:
        if self.pool is not None and isinstance(request, m.WatchTrades):
            return streams.trades(self.pool.feed(streams.PUBLIC), request, cash=self.cash)
        if self.pool is not None and isinstance(request, streams.Context):
            return streams.contexts(self.pool.feed(streams.PUBLIC), request, cash=self.cash)
        if self.pool is not None and isinstance(request, m.WatchOrderBook):
            return streams.books(self.pool.feed(streams.PUBLIC), request, cash=self.cash)
        if self.pool is not None and isinstance(request, m.WatchCandles):
            return streams.candles(self.pool.feed(streams.PUBLIC), request, cash=self.cash)
        return super()._stream(request)

    async def _prepare(self, req: m.Write) -> Row:
        if isinstance(req, amend.Request):
            return await amend.prepare(req, cash=self.cash)
        if isinstance(req, trigger.PlaceTriggerOrder):
            return await trigger.prepare(req)
        if isinstance(req, batch.PlaceBatchOrders):
            return await batch.placement(req, cash=self.cash)
        if isinstance(req, batch.CancelOrder) and req.many:
            return await batch.prepare(req, cash=self.cash)
        if isinstance(req, (trade.PlaceOrder, trade.CancelOrder)):
            return await trade.prepare(req, cash=self.cash)
        return await super()._prepare(req)

    async def _authorize(self, req: m.Write, plan: Row) -> Send:
        if isinstance(req, amend.Request):
            return await amend.authorize(req, plan)
        if isinstance(req, trigger.PlaceTriggerOrder):
            return await trigger.authorize(req, plan)
        if isinstance(req, batch.PlaceBatchOrders):
            return await batch.place(req, plan)
        if isinstance(req, batch.CancelOrder) and req.many:
            return await batch.authorize(req, plan)
        if isinstance(req, (trade.PlaceOrder, trade.CancelOrder)):
            return await trade.authorize(req, plan)
        return await super()._authorize(req, plan)

    async def _read(self, req: m.Request) -> Row:
        if isinstance(req, ledger.GetNonFundingLedgerUpdates):
            return await ledger.updates(req)
        if isinstance(req, ledger.GetFundingPayments):
            return await ledger.funding(req)
        if isinstance(req, (history.GetOrderHistory, history.GetFillHistory)):
            spec = market.resolve(await market.instruments(cash=self.cash), req.symbol)
            return await history.archive(req, coin=spec.symbol, asset_id=spec.asset_id)
        if isinstance(
            req,
            (
                read.GetBalance,
                read.GetFeeRates,
                read.GetPositions,
                read.GetOrder,
                read.GetOpenOrders,
                read.GetFills,
            ),
        ):
            return await read.read(req, cash=self.cash)
        return await self._market(req)

    async def _market(self, req: m.Request) -> Row:
        if isinstance(req, market.GetInstruments):
            markets = await market.instruments(cash=self.cash)
            items = [
                v.model_dump(mode='json')
                for v in markets.values()
                if not v.delisted
                and (not req.base or req.base.casefold() == v.base.casefold())
                and (not req.search or req.search.casefold() in v.symbol.casefold())
            ]
            delisted = sum(v.delisted for v in markets.values())
            return catalog_snapshot(items, len(markets) - delisted, unavailable=delisted)
        if isinstance(req, m.GetInstrument):
            return (await self.market.get_instrument(req.symbol)).model_dump(mode='json')
        if isinstance(req, (m.GetFundingRateHistory, m.GetCandles)):
            return (
                await bars.rates(req)
                if isinstance(req, m.GetFundingRateHistory)
                else await bars.snapshot(req, cash=self.cash)
            )
        if isinstance(req, m.GetOrderBook):
            return await market.book(req, cash=self.cash)
        if isinstance(req, (m.GetTicker, m.GetMarkPrice, market.GetFundingRate, m.GetOpenInterest)):
            data = await market.context(req.symbol, cash=self.cash)
            if isinstance(req, m.GetTicker):
                return data
            field = (
                'markPx'
                if isinstance(req, m.GetMarkPrice)
                else 'openInterest'
                if isinstance(req, m.GetOpenInterest)
                else 'funding'
            )
            if field not in data:
                raise ValueError('Missing native market field')
            return {'instId': req.symbol, field: data[field]}
        raise ValueError('Unknown Hyperliquid read')


class HyperliquidSpot(Hyperliquid):
    product = 'spot'
    capabilities = Features(
        operations=SHARED | WRITES,
        public_reads=SHARED,
        stream_depths=streams.DEPTHS,
        stream_intervals=tuple(bars.INTERVALS),
        stream_views=streams.VIEWS,
    )
