"""USDT linear perpetual contracts on HTX."""

from functools import partial
from typing import TYPE_CHECKING

from votli.core import models as m
from votli.core.events import emit
from votli.exchanges.htx import history, market, read
from votli.exchanges.htx.actions import NativeCancel, NativeClose
from votli.exchanges.htx.client import CONTRACT_NETWORK, Client
from votli.exchanges.htx.settings import NativeSettings
from votli.exchanges.htx.trade import HTXOrders
from votli.exchanges.htx.trigger import NativeTrailing, NativeTrigger
from votli.products.derivatives import models as dm
from votli.products.derivatives.base import Derivative
from votli.products.derivatives.capabilities import DerivativeCapabilities
from votli.products.derivatives.contracts import native_contract
from votli.products.market.candles import Grid


if TYPE_CHECKING:
    from votli.core.values import Row


class HTX(Derivative):
    candle_grid = Grid(utc_offset_hours=8, page_days=730)
    name = 'htx'
    network_scope = CONTRACT_NETWORK
    settings = NativeSettings
    cancellation = NativeCancel
    closing = NativeClose
    trigger = NativeTrigger
    trailing = NativeTrailing
    capabilities = DerivativeCapabilities(
        long_short_samples=('top-accounts', 'top-positions'),
        long_short_periods=market.RATIO_PERIODS,
        long_short_limit=30,
        fill_history_window_days=2,
        order_history_window_days=2,
        order_client_input=True,
        operations=frozenset(
            {
                m.GetInstrument,
                m.GetInstruments,
                m.GetTicker,
                m.GetOrderBook,
                m.GetRecentTrades,
                m.GetFundingRate,
                m.GetFundingRateHistory,
                m.GetOpenInterest,
                dm.GetLongShortRatio,
                m.GetIndexPrice,
                m.GetMarkPrice,
                m.GetCandles,
                m.GetBalance,
                m.GetFeeRates,
                m.GetPermissions,
                dm.GetPositionMode,
                dm.SetPositionMode,
                dm.GetMarginMode,
                dm.GetLeverage,
                dm.SetLeverage,
                dm.AdjustIsolatedMargin,
                dm.GetMaxOrderSize,
                m.GetPositions,
                dm.GetOpenAlgoOrders,
                dm.GetAlgoOrder,
                dm.PlaceAlgoOrder,
                dm.PlaceTriggerOrder,
                dm.PlaceTrailingStop,
                m.GetOpenOrders,
                m.GetOrder,
                m.GetFills,
                m.GetFillHistory,
                m.GetOrderHistory,
                dm.GetAlgoOrderHistory,
                m.GetBills,
                dm.PlaceOrder,
                dm.ClosePosition,
                dm.PlaceBatchOrders,
                dm.CancelOrder,
                m.CancelAllOrders,
                dm.CancelAlgoOrder,
            }
        ),
        native_unit=m.QuantityUnit.CONTRACT,
        position_mode_scope='product',
        max_size_scope='order_price_type',
        max_size_price_types=read.PRICE_TYPES,
        margin_mode_scope='order',
        isolated_hedge_leverage='per-side',
        position_modes=('hedge', 'one-way'),
        market_order=True,
        limit_order=True,
        post_only=True,
        time_in_force=('gtc', 'ioc', 'fok'),
        reduce_only=True,
        hedge_reduce_only_via='position-side',
        attached_protection=True,
        attached_trigger_types=('last', 'mark'),
        cancel_limit=10,
        cancel_all_kinds=('ordinary',),
        close_position_method='close-position',
        batch_limit=None,
        batch_protection=True,
        trigger_filter=True,
        trigger_direction='inferred',
        trigger_price_types=('last',),
        trigger_order_types=('limit',),
        trigger_close_modes=('hedge',),
        algo_client_lookup=True,
        algo_lookup_types=('tp', 'sl', 'tpsl'),
        trailing_filter=True,
        trailing_scope='quantity',
        trailing_callbacks=('pct',),
        trailing_trigger_types=('native',),
        trailing_price_matches=('optimal_5', 'optimal_10', 'optimal_20'),
        attached_limit_protection=True,
        position_limit_protection=True,
        candle_window=True,
        candle_page_days=candle_grid.page_days,
        candle_intervals=tuple(market.INTERVALS),
        candle_limit=1000,
        funding_history_window=True,
        funding_history_limit=100,
        book_limit=100,
        recent_trades_limit=100,
    )

    normalize_symbol = staticmethod(market.normalize)
    validate_client_id = staticmethod(read.client_id)

    @classmethod
    async def _instrument(cls, symbol: str) -> dm.Instrument:
        return await market.instrument(symbol, dated=cls.product == 'usdt_futures')

    @classmethod
    async def _instruments(cls) -> list[Row]:
        return await market.instruments(dated=cls.product == 'usdt_futures')

    @classmethod
    def _parse_instrument(cls, item: Row) -> dm.Instrument:
        return market.parse(item, dated=cls.product == 'usdt_futures')

    _candles = staticmethod(market.candles)
    _trades = staticmethod(market.trades)
    _book = staticmethod(market.book)
    _interest = staticmethod(market.interest)
    _long_short = staticmethod(market.long_short)
    _reference = staticmethod(market.reference)
    _funding = staticmethod(market.funding)
    _fees = staticmethod(read.fees)
    _max_size = staticmethod(read.max_size)

    async def _market_read(self, request: dm.MarketRead) -> Row:
        result = await super()._market_read(request)
        if isinstance(request, m.GetMarkPrice):
            result.update(markSource='1min_close', timestampKind='bar_open')
        return result

    @staticmethod
    async def _permissions() -> int:
        emit(venue='htx', **await read.permissions())
        return 0

    @classmethod
    async def _read(cls, args: dm.ReadRequest) -> int:
        if isinstance(args, m.GetTicker):
            await cls._instrument(args.symbol)
            data = {'data': [await market.ticker(args.symbol)]}
        elif isinstance(
            args, (m.GetFillHistory, m.GetBills, m.GetOrderHistory, dm.GetAlgoOrderHistory)
        ):
            data = await history.fetch(Client(), args)
        else:
            data = await read.query(Client(), args)
        emit(venue='htx', action=args.operation, instId=getattr(args, 'symbol', None), **data)
        return 0

    @staticmethod
    async def _write(args: dm.WriteRequest) -> int:
        return await HTXOrders(args).run()


class DeliveryOrders(HTXOrders):
    product = 'usdt_futures'
    instrument = staticmethod(partial(market.instrument, dated=True))


class HTXFutures(HTX):
    product = 'usdt_futures'
    normalize_symbol = staticmethod(market.delivery_symbol)
    capabilities = native_contract(
        HTX.capabilities,
        funding=False,
        margin_modes=('cross',),
        multi_cancel=True,
        extra=(
            dm.GetLongShortRatio,
            m.GetFillHistory,
            m.GetBills,
            m.GetOrderHistory,
            dm.GetAlgoOrderHistory,
            dm.PlaceBatchOrders,
            m.CancelAllOrders,
            dm.ClosePosition,
            dm.GetAlgoOrder,
            dm.PlaceAlgoOrder,
            dm.CancelAlgoOrder,
            dm.PlaceTriggerOrder,
            dm.PlaceTrailingStop,
        ),
    )

    @staticmethod
    async def _write(args: dm.WriteRequest) -> int:
        return await DeliveryOrders(args).run()
