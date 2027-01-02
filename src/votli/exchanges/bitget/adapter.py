"""Native Bitget perpetual products."""

from dataclasses import replace
from functools import partial
from typing import TYPE_CHECKING

from votli.core import models as m
from votli.core.events import emit
from votli.core.rest import identifier
from votli.exchanges.bitget import market, read, streams
from votli.exchanges.bitget.cancel import NativeCancel
from votli.exchanges.bitget.capacity import max_size
from votli.exchanges.bitget.client import NETWORK, Client
from votli.exchanges.bitget.close import NativeClose
from votli.exchanges.bitget.fees import fees
from votli.exchanges.bitget.settings import NativeSettings
from votli.exchanges.bitget.trade import BitgetOrders
from votli.exchanges.bitget.trailing import NativeTrailing
from votli.exchanges.bitget.trigger import NativeTrigger
from votli.products.derivatives import models as dm
from votli.products.derivatives.base import Contract
from votli.products.derivatives.capabilities import DerivativeCapabilities
from votli.products.derivatives.contracts import native_contract


if TYPE_CHECKING:
    from collections.abc import AsyncGenerator

    from votli.core.values import Row


class Bitget(Contract):
    candle_grid = market.CONTRACT_GRID
    name = 'bitget'
    network_scope = replace(NETWORK, streams=(streams.PUBLIC, streams.LIQUIDATIONS))
    settlement = 'USDT'
    settings = NativeSettings
    closing = NativeClose
    cancellation = NativeCancel
    trigger = NativeTrigger
    capabilities = DerivativeCapabilities(
        stream_symbol_limit=32,
        liquidation_scope='usdt-futures',
        stream_depths=tuple(streams.DEPTHS),
        stream_intervals=tuple(streams.INTERVALS),
        stream_views=(
            (m.WatchOrderBook, 1500),
            (m.WatchTicker, 1500),
            (m.WatchMarkPrice, 1500),
            (m.WatchIndexPrice, 1500),
            (m.WatchFundingRate, 1500),
            (m.WatchOpenInterest, 1500),
        ),
        long_short_samples=('active-accounts', 'active-positions'),
        long_short_periods=('5m', '15m', '30m', '1h', '2h', '4h', '6h', '12h', '1Dutc'),
        long_short_limit=30,
        fill_history_window_days=7,
        order_history_window_days=7,
        order_history_retention_days=90,
        order_client_input=True,
        position_mode_scope='product',
        position_mode_reference=True,
        margin_mode_scope='symbol',
        isolated_hedge_leverage='both-or-side',
        native_unit=m.QuantityUnit.BASE,
        operations=frozenset(
            {
                m.GetInstrument,
                m.GetInstruments,
                m.GetTicker,
                dm.GetPositionMode,
                dm.SetPositionMode,
                dm.GetMarginMode,
                dm.SetMarginMode,
                dm.GetLeverage,
                dm.AdjustIsolatedMargin,
                dm.SetLeverage,
                m.GetFundingRate,
                m.GetFundingRateHistory,
                m.GetRecentTrades,
                m.WatchTrades,
                m.WatchOrderBook,
                m.WatchCandles,
                m.WatchLiquidations,
                m.WatchTicker,
                m.WatchMarkPrice,
                m.WatchIndexPrice,
                m.WatchFundingRate,
                m.WatchOpenInterest,
                m.GetOrderBook,
                m.GetCandles,
                m.GetOpenInterest,
                dm.GetLongShortRatio,
                m.GetMarkPrice,
                m.GetIndexPrice,
                m.GetPermissions,
                dm.GetMaxOrderSize,
                m.GetFeeRates,
                m.GetBalance,
                m.GetPositions,
                dm.GetPositionHistory,
                m.GetBills,
                m.GetOrder,
                m.GetOpenOrders,
                dm.GetAlgoOrder,
                dm.GetOpenAlgoOrders,
                m.GetFills,
                m.GetFillHistory,
                m.GetOrderHistory,
                dm.PlaceOrder,
                dm.ClosePosition,
                dm.PlaceTrailingStop,
                dm.PlaceTriggerOrder,
                dm.PlaceBatchOrders,
                dm.AmendOrder,
                dm.CancelOrder,
                m.CancelAllOrders,
                dm.PlaceAlgoOrder,
                dm.AmendAlgoOrder,
                dm.CancelAlgoOrder,
            }
        ),
        position_history_kind='position_history',
        candle_window=True,
        candle_page_limit=candle_grid.page_limit,
        candle_page_days=candle_grid.page_days,
        candle_intervals=tuple(market.INTERVALS),
        funding_history_limit=100,
        max_size_scope='position_side',
        trailing_scope='quantity',
        trailing_callbacks=('pct',),
        trailing_trigger_types=('last', 'mark'),
        trailing_activation_required=True,
        recent_trades_limit=100,
        book_limit=100,
        book_depths=(1, 5, 15, 50, 100),
        candle_limit=1000,
        position_modes=('hedge', 'one-way'),
        market_order=True,
        limit_order=True,
        close_position_method='flash-close',
        cancel_all_kinds=('ordinary', 'trigger'),
        position_limit_protection=True,
        attached_limit_protection=True,
        trigger_direction='inferred',
        trigger_filter=True,
        post_only=True,
        reduce_only=True,
        hedge_reduce_only_via='trade-side',
        time_in_force=('gtc', 'ioc', 'fok'),
        attached_protection=True,
        batch_protection=True,
        amend_replaces_order=True,
        batch_limit=50,
        cancel_limit=50,
        algo_client_lookup=True,
    )
    _reference = staticmethod(market.reference)
    _funding = staticmethod(market.funding)
    _max_size = staticmethod(max_size)
    trailing = NativeTrailing
    _fees = staticmethod(fees)
    _interest = staticmethod(market.interest)
    _long_short = staticmethod(market.long_short)
    _trades = staticmethod(market.trades)
    _book = staticmethod(market.book)
    _candles = staticmethod(market.candles)

    def _stream(self, request: m.Watch) -> AsyncGenerator[Row]:
        if self.pool is not None and isinstance(request, m.WatchTrades):
            return streams.trades(self.pool.feed(streams.PUBLIC), request)
        if self.pool is not None and isinstance(request, streams.Ticker):
            return streams.tickers(self.pool.feed(streams.PUBLIC), request)
        if self.pool is not None and isinstance(request, m.WatchOrderBook):
            return streams.books(self.pool.feed(streams.PUBLIC), request)
        if self.pool is not None and isinstance(request, m.WatchCandles):
            return streams.candles(self.pool.feed(streams.PUBLIC), request)
        if self.pool is not None and isinstance(request, m.WatchLiquidations):
            return streams.liquidations(self.pool.feed(streams.LIQUIDATIONS))
        return super()._stream(request)

    def _event(self, request: m.Request, event: Row) -> Row:
        result = super()._event(request, event)
        if isinstance(request, m.WatchLiquidations):
            result.update(quantityUnit='quote', quoteUnit='USDT')
        return result

    @classmethod
    def normalize_symbol(cls, symbol: str) -> str:
        return market.normalize(symbol, settle=cls.settlement)

    validate_client_id = staticmethod(identifier)

    @classmethod
    async def _instrument(cls, symbol: str) -> dm.Instrument:
        return await market.instrument(symbol, settle=cls.settlement)

    @classmethod
    async def _instruments(cls) -> list[Row]:
        return await market.instruments(settle=cls.settlement)

    @classmethod
    def _parse_instrument(cls, data: Row) -> dm.Instrument:
        return market.parse_instrument(data, settle=cls.settlement)

    @staticmethod
    async def _permissions() -> int:
        emit(venue='bitget', **await read.permissions(Client()))
        return 0

    @classmethod
    async def _read(cls, args: dm.ReadRequest) -> int:
        if isinstance(args, m.GetTicker):
            await cls._instrument(args.symbol)
            result = {'data': [await market.ticker(args.symbol)]}
        else:
            result = await read.query(Client(cls.settlement), args)
        emit(
            venue='bitget',
            **({'action': args.action, 'instId': getattr(args, 'symbol', None)} | result),
        )
        return 0

    @staticmethod
    async def _write(args: dm.WriteRequest) -> int:
        return await BitgetOrders(args).run()


class USDCOrders(BitgetOrders):
    product = 'usdc_perpetual'
    instrument = staticmethod(partial(market.instrument, settle='USDC'))


class BitgetUSDC(Bitget):
    product = 'usdc_perpetual'
    settlement = 'USDC'
    capabilities = native_contract(
        Bitget.capabilities,
        multi_cancel=True,
        extra=(
            m.GetFillHistory,
            m.GetBills,
            dm.GetPositionHistory,
            m.GetOrderHistory,
            dm.AmendOrder,
            dm.PlaceBatchOrders,
            m.CancelAllOrders,
            dm.ClosePosition,
            dm.PlaceAlgoOrder,
            dm.GetAlgoOrder,
            dm.AmendAlgoOrder,
            dm.CancelAlgoOrder,
            dm.PlaceTriggerOrder,
            dm.PlaceTrailingStop,
        ),
    )

    @staticmethod
    async def _write(args: dm.WriteRequest) -> int:
        return await USDCOrders(args).run()
