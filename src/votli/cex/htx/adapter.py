"""USDT linear perpetual contracts on HTX."""

from functools import partial
from typing import TYPE_CHECKING

from votli import models as m
from votli.cex.base import Derivative
from votli.cex.htx import history, market, read
from votli.cex.htx.actions import NativeCancel, NativeClose
from votli.cex.htx.client import Client
from votli.cex.htx.settings import NativeSettings
from votli.cex.htx.trade import HTXOrders
from votli.cex.htx.trigger import NativeTrailing, NativeTrigger
from votli.cex.products import native_contract
from votli.core.events import emit


if TYPE_CHECKING:
    from votli.core.values import Row


class HTX(Derivative):
    name = 'htx'
    settings = NativeSettings
    cancellation = NativeCancel
    closing = NativeClose
    trigger = NativeTrigger
    trailing = NativeTrailing
    capabilities = m.DerivativeCapabilities(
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
                m.GetIndexPrice,
                m.GetMarkPrice,
                m.GetCandles,
                m.GetBalance,
                m.GetFeeRates,
                m.GetPermissions,
                m.GetPositionMode,
                m.SetPositionMode,
                m.GetMarginMode,
                m.GetLeverage,
                m.SetLeverage,
                m.AdjustIsolatedMargin,
                m.GetMaxOrderSize,
                m.GetPositions,
                m.GetOpenAlgoOrders,
                m.GetAlgoOrder,
                m.PlaceAlgoOrder,
                m.PlaceTriggerOrder,
                m.PlaceTrailingStop,
                m.GetOpenOrders,
                m.GetOrder,
                m.GetFills,
                m.GetFillHistory,
                m.GetOrderHistory,
                m.GetAlgoOrderHistory,
                m.GetBills,
                m.PlaceOrder,
                m.ClosePosition,
                m.PlaceBatchOrders,
                m.CancelOrder,
                m.CancelAllOrders,
                m.CancelAlgoOrder,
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
        candle_intervals=tuple(market.INTERVALS),
        candle_limit=1000,
        funding_history_limit=100,
        book_limit=100,
        recent_trades_limit=100,
    )

    normalize_symbol = staticmethod(market.normalize)
    validate_client_id = staticmethod(read.client_id)

    @classmethod
    async def _instrument(cls, symbol: str) -> m.Instrument:
        return await market.instrument(symbol, dated=cls.product == 'usdt_futures')

    @classmethod
    async def _instruments(cls) -> list[Row]:
        return await market.instruments(dated=cls.product == 'usdt_futures')

    @classmethod
    def _parse_instrument(cls, item: Row) -> m.Instrument:
        return market.parse(item, dated=cls.product == 'usdt_futures')

    _candles = staticmethod(market.candles)
    _trades = staticmethod(market.trades)
    _book = staticmethod(market.book)
    _interest = staticmethod(market.interest)
    _reference = staticmethod(market.reference)
    _funding = staticmethod(market.funding)
    _fees = staticmethod(read.fees)
    _max_size = staticmethod(read.max_size)

    async def _market_read(self, request: m.MarketRead) -> Row:
        result = await super()._market_read(request)
        if isinstance(request, m.GetMarkPrice):
            result.update(markSource='1min_close', timestampKind='bar_open')
        return result

    @staticmethod
    async def _permissions() -> int:
        emit(venue='htx', **await read.permissions())
        return 0

    @classmethod
    async def _read(cls, args: m.ReadRequest) -> int:
        if isinstance(args, m.GetTicker):
            await cls._instrument(args.symbol)
            data = {'data': [await market.ticker(args.symbol)]}
        elif isinstance(
            args, (m.GetFillHistory, m.GetBills, m.GetOrderHistory, m.GetAlgoOrderHistory)
        ):
            data = await history.fetch(Client(), args)
        else:
            data = await read.query(Client(), args)
        emit(venue='htx', action=args.operation, instId=getattr(args, 'symbol', None), **data)
        return 0

    @staticmethod
    async def _write(args: m.WriteRequest) -> int:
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
            m.GetFillHistory,
            m.GetBills,
            m.GetOrderHistory,
            m.GetAlgoOrderHistory,
            m.PlaceBatchOrders,
            m.CancelAllOrders,
            m.ClosePosition,
            m.GetAlgoOrder,
            m.PlaceAlgoOrder,
            m.CancelAlgoOrder,
            m.PlaceTriggerOrder,
            m.PlaceTrailingStop,
        ),
    )

    @staticmethod
    async def _write(args: m.WriteRequest) -> int:
        return await DeliveryOrders(args).run()
