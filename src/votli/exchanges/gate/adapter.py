"""Native Gate USDT perpetual adapter."""

from dataclasses import replace
from typing import TYPE_CHECKING

from votli.core import models as m
from votli.core.events import emit
from votli.exchanges.gate import dated_history, market, read, streams
from votli.exchanges.gate.cancel import NativeCancel
from votli.exchanges.gate.client import NETWORK, Client, client_id
from votli.exchanges.gate.close import NativeClose
from votli.exchanges.gate.fees import delivery_fees, fees
from votli.exchanges.gate.settings import NativeSettings
from votli.exchanges.gate.trade import GateOrders
from votli.exchanges.gate.trailing import NativeTrailing
from votli.exchanges.gate.trigger import NativeTrigger
from votli.products.derivatives import models as dm
from votli.products.derivatives.base import Contract
from votli.products.derivatives.capabilities import DerivativeCapabilities
from votli.products.derivatives.contracts import native_contract
from votli.products.market.candles import Grid


if TYPE_CHECKING:
    from collections.abc import AsyncGenerator

    from votli.core.values import Row


class Gate(Contract):
    candle_grid = Grid()
    name = 'gate'
    network_scope = replace(NETWORK, streams=(streams.PUBLIC,))
    inverse = False
    settings = NativeSettings
    closing = NativeClose
    cancellation = NativeCancel
    trigger = NativeTrigger
    amend_batch = GateOrders
    trailing = NativeTrailing
    capabilities = DerivativeCapabilities(
        stream_symbol_limit=32,
        single_symbol_streams=frozenset({m.WatchCandles, m.WatchOpenInterest}),
        stream_intervals=streams.INTERVALS,
        stream_depths=streams.DEPTHS,
        stream_views=(
            (m.WatchOpenInterest, 300_000),
            (m.WatchOrderBook, 1500),
            (m.WatchMarkPrice, 2500),
            (m.WatchIndexPrice, 2500),
            (m.WatchFundingRate, 2500),
        ),
        long_short_samples=tuple(market.RATIO_FIELDS),
        long_short_periods=('5m', '1m', '15m', '30m', '1h', '2h', '4h', '6h', '8h', '12h', '1d'),
        long_short_limit=2000,
        fill_history_window_days=7,
        order_history_window_days=7,
        order_client_input=True,
        position_mode_scope='product',
        position_mode_reference=False,
        margin_mode_scope='symbol',
        isolated_hedge_leverage='shared',
        native_unit=m.QuantityUnit.CONTRACT,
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
                m.WatchOpenInterest,
                m.WatchTicker,
                m.WatchMarkPrice,
                m.WatchIndexPrice,
                m.WatchFundingRate,
                m.GetOrderBook,
                m.GetCandles,
                m.GetOpenInterest,
                dm.GetPositionTiers,
                dm.GetLongShortRatio,
                m.GetMarkPrice,
                m.GetIndexPrice,
                m.GetPermissions,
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
                dm.GetAlgoOrderHistory,
                dm.PlaceOrder,
                dm.ClosePosition,
                dm.PlaceTrailingStop,
                dm.PlaceTriggerOrder,
                dm.PlaceBatchOrders,
                dm.AmendBatchOrders,
                dm.AmendOrder,
                dm.CancelOrder,
                m.CancelAllOrders,
                dm.PlaceAlgoOrder,
                dm.AmendAlgoOrder,
                dm.CancelAlgoOrder,
            }
        ),
        position_history_kind='position_close',
        candle_window=True,
        candle_intervals=tuple(market.INTERVALS),
        funding_history_window=True,
        funding_history_limit=100,
        amend_batch_limit=10,
        trailing_scope='quantity',
        trailing_callbacks=('pct', 'distance'),
        trailing_trigger_types=('last', 'mark', 'index'),
        trailing_filter=True,
        recent_trades_limit=100,
        book_limit=100,
        candle_limit=2000,
        position_modes=('hedge', 'one-way'),
        market_order=True,
        partial_amend=True,
        limit_order=True,
        close_position_method='auto-size',
        cancel_all_kinds=('ordinary', 'algo'),
        position_limit_protection=True,
        trigger_direction='explicit',
        post_only=True,
        reduce_only=True,
        hedge_reduce_only_via='flag',
        time_in_force=('gtc', 'ioc', 'fok'),
        attached_protection=True,
        batch_protection=True,
        batch_limit=10,
        cancel_limit=20,
        algo_client_lookup=False,
    )
    _reference = staticmethod(market.reference)
    _funding = staticmethod(market.funding)
    _fees = staticmethod(fees)
    _interest = staticmethod(market.interest)
    _tiers = staticmethod(market.tiers)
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
        if self.pool is not None and isinstance(request, m.WatchOpenInterest):
            return streams.interest(self.pool.feed(streams.PUBLIC), request)
        return super()._stream(request)

    normalize_symbol = staticmethod(market.normalize)
    validate_client_id = staticmethod(client_id)
    _instrument = staticmethod(market.instrument)

    @classmethod
    async def _instruments(cls) -> list[Row]:
        return await market.instruments(inverse=cls.inverse, delivery=cls.product == 'usdt_futures')

    @classmethod
    def _parse_instrument(cls, data: Row) -> dm.Instrument:
        return market.parse_instrument(data, inverse=cls.inverse)

    @classmethod
    async def _permissions(cls) -> int:
        emit(
            venue='gate',
            **await read.permissions(
                Client(inverse=cls.inverse, delivery=cls.product == 'usdt_futures')
            ),
        )
        return 0

    @classmethod
    async def _read(cls, args: dm.ReadRequest) -> int:
        if isinstance(args, m.GetTicker):
            await market.instrument(args.symbol)
            result = {'data': [await market.ticker(args.symbol)]}
        elif isinstance(args, m.Archive) and cls.product == 'usdt_futures':
            result = await dated_history.fetch(Client(delivery=True), args)
        else:
            result = await read.query(
                Client(inverse=cls.inverse, delivery=cls.product == 'usdt_futures'), args
            )
        emit(
            venue='gate',
            **({'action': args.action, 'instId': getattr(args, 'symbol', None)} | result),
        )
        return 0

    @staticmethod
    async def _write(args: dm.WriteRequest) -> int:
        return await GateOrders(args).run()


class InverseOrders(GateOrders):
    product = 'coin_perpetual'


class GateInverse(Gate):
    amend_batch = InverseOrders
    product = 'coin_perpetual'
    inverse = True
    normalize_symbol = staticmethod(market.inverse_symbol)
    capabilities = native_contract(
        Gate.capabilities,
        inverse=True,
        multi_cancel=True,
        extra=(
            dm.GetPositionTiers,
            dm.GetLongShortRatio,
            dm.AmendOrder,
            dm.PlaceBatchOrders,
            dm.AmendBatchOrders,
            m.CancelAllOrders,
            dm.ClosePosition,
            dm.GetAlgoOrder,
            dm.PlaceAlgoOrder,
            dm.AmendAlgoOrder,
            dm.CancelAlgoOrder,
            dm.PlaceTriggerOrder,
            dm.PlaceTrailingStop,
            m.GetFillHistory,
            dm.GetPositionHistory,
            m.GetBills,
            m.GetOrderHistory,
            dm.GetAlgoOrderHistory,
        ),
    )

    def validate(self, request: m.Request) -> None:
        super().validate(request)
        if isinstance(request, m.GetBalance) and request.asset != 'BTC':
            raise ValueError('Gate inverse margin is BTC')

    @staticmethod
    async def _write(args: dm.WriteRequest) -> int:
        return await InverseOrders(args).run()


class DeliveryOrders(GateOrders):
    product = 'usdt_futures'


class DeliveryTrigger(NativeTrigger):
    order_class = DeliveryOrders


class GateFutures(Gate):
    trigger = DeliveryTrigger
    product = 'usdt_futures'
    normalize_symbol = staticmethod(market.delivery_symbol)
    _fees = staticmethod(delivery_fees)
    capabilities = DerivativeCapabilities(
        order_client_input=True,
        position_history_kind='position_close',
        native_unit=m.QuantityUnit.CONTRACT,
        operations=frozenset(
            {
                m.GetInstrument,
                m.GetInstruments,
                m.GetTicker,
                m.GetOpenInterest,
                dm.GetPositionTiers,
                m.GetCandles,
                m.GetIndexPrice,
                m.GetMarkPrice,
                m.GetOrderBook,
                m.GetRecentTrades,
                m.GetOrder,
                m.GetOpenOrders,
                dm.GetOpenAlgoOrders,
                m.GetFills,
                m.GetPositions,
                m.GetBalance,
                m.GetPermissions,
                m.GetFeeRates,
                m.GetBills,
                m.GetFillHistory,
                m.GetOrderHistory,
                dm.GetPositionHistory,
                dm.GetAlgoOrderHistory,
                dm.GetAlgoOrder,
                dm.PlaceOrder,
                dm.PlaceTriggerOrder,
                dm.PlaceAlgoOrder,
                dm.CancelAlgoOrder,
                m.CancelAllOrders,
                dm.ClosePosition,
                dm.CancelOrder,
            }
        ),
        position_modes=('one-way',),
        position_limit_protection=True,
        cancel_all_kinds=('ordinary', 'algo'),
        close_position_method='close-order',
        trigger_direction='explicit',
        limit_order=True,
        market_order=True,
        reduce_only=True,
        time_in_force=('gtc', 'ioc', 'fok'),
        post_only=True,
        cancel_limit=1,
        candle_window=True,
        candle_intervals=tuple(market.INTERVALS),
        candle_limit=1000,
        book_limit=100,
        recent_trades_limit=100,
    )

    @classmethod
    def _parse_instrument(cls, data: Row) -> dm.Instrument:
        return market.delivery_spec(data)

    @staticmethod
    async def _write(args: dm.WriteRequest) -> int:
        return await DeliveryOrders(args).run()
