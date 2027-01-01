"""Native Gate USDT perpetual adapter."""

from typing import TYPE_CHECKING

from votli import models as m
from votli.cex.base import Derivative
from votli.cex.gate import dated_history, market, read
from votli.cex.gate.cancel import NativeCancel
from votli.cex.gate.client import Client, client_id
from votli.cex.gate.close import NativeClose
from votli.cex.gate.fees import delivery_fees, fees
from votli.cex.gate.settings import NativeSettings
from votli.cex.gate.trade import GateOrders
from votli.cex.gate.trailing import NativeTrailing
from votli.cex.gate.trigger import NativeTrigger
from votli.cex.products import native_contract
from votli.core.events import emit


if TYPE_CHECKING:
    from votli.core.values import Row


class Gate(Derivative):
    name = 'gate'
    inverse = False
    settings = NativeSettings
    closing = NativeClose
    cancellation = NativeCancel
    trigger = NativeTrigger
    amend_batch = GateOrders
    trailing = NativeTrailing
    capabilities = m.DerivativeCapabilities(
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
                m.GetPositionMode,
                m.SetPositionMode,
                m.GetMarginMode,
                m.SetMarginMode,
                m.GetLeverage,
                m.AdjustIsolatedMargin,
                m.SetLeverage,
                m.GetFundingRate,
                m.GetFundingRateHistory,
                m.GetRecentTrades,
                m.GetOrderBook,
                m.GetCandles,
                m.GetOpenInterest,
                m.GetMarkPrice,
                m.GetIndexPrice,
                m.GetPermissions,
                m.GetFeeRates,
                m.GetBalance,
                m.GetPositions,
                m.GetPositionHistory,
                m.GetBills,
                m.GetOrder,
                m.GetOpenOrders,
                m.GetAlgoOrder,
                m.GetOpenAlgoOrders,
                m.GetFills,
                m.GetFillHistory,
                m.GetOrderHistory,
                m.GetAlgoOrderHistory,
                m.PlaceOrder,
                m.ClosePosition,
                m.PlaceTrailingStop,
                m.PlaceTriggerOrder,
                m.PlaceBatchOrders,
                m.AmendBatchOrders,
                m.AmendOrder,
                m.CancelOrder,
                m.CancelAllOrders,
                m.PlaceAlgoOrder,
                m.AmendAlgoOrder,
                m.CancelAlgoOrder,
            }
        ),
        position_history_kind='position_close',
        candle_intervals=tuple(market.INTERVALS),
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
    _trades = staticmethod(market.trades)
    _book = staticmethod(market.book)
    _candles = staticmethod(market.candles)
    normalize_symbol = staticmethod(market.normalize)
    validate_client_id = staticmethod(client_id)
    _instrument = staticmethod(market.instrument)

    @classmethod
    async def _instruments(cls) -> list[Row]:
        return await market.instruments(inverse=cls.inverse, delivery=cls.product == 'usdt_futures')

    @classmethod
    def _parse_instrument(cls, data: Row) -> m.Instrument:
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
    async def _read(cls, args: m.ReadRequest) -> int:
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
    async def _write(args: m.WriteRequest) -> int:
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
            m.AmendOrder,
            m.PlaceBatchOrders,
            m.AmendBatchOrders,
            m.CancelAllOrders,
            m.ClosePosition,
            m.GetAlgoOrder,
            m.PlaceAlgoOrder,
            m.AmendAlgoOrder,
            m.CancelAlgoOrder,
            m.PlaceTriggerOrder,
            m.PlaceTrailingStop,
            m.GetFillHistory,
            m.GetPositionHistory,
            m.GetBills,
            m.GetOrderHistory,
            m.GetAlgoOrderHistory,
        ),
    )

    def validate(self, request: m.Request) -> None:
        super().validate(request)
        if isinstance(request, m.GetBalance) and request.asset != 'BTC':
            raise ValueError('Gate inverse margin is BTC')

    @staticmethod
    async def _write(args: m.WriteRequest) -> int:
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
    capabilities = m.DerivativeCapabilities(
        position_history_kind='position_close',
        native_unit=m.QuantityUnit.CONTRACT,
        operations=frozenset(
            {
                m.GetInstrument,
                m.GetInstruments,
                m.GetTicker,
                m.GetOpenInterest,
                m.GetCandles,
                m.GetIndexPrice,
                m.GetMarkPrice,
                m.GetOrderBook,
                m.GetRecentTrades,
                m.GetOrder,
                m.GetOpenOrders,
                m.GetOpenAlgoOrders,
                m.GetFills,
                m.GetPositions,
                m.GetBalance,
                m.GetPermissions,
                m.GetFeeRates,
                m.GetBills,
                m.GetFillHistory,
                m.GetOrderHistory,
                m.GetPositionHistory,
                m.GetAlgoOrderHistory,
                m.GetAlgoOrder,
                m.PlaceOrder,
                m.PlaceTriggerOrder,
                m.PlaceAlgoOrder,
                m.CancelAlgoOrder,
                m.CancelAllOrders,
                m.ClosePosition,
                m.CancelOrder,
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
        candle_intervals=tuple(market.INTERVALS),
        candle_limit=1000,
        book_limit=100,
        recent_trades_limit=100,
    )

    @classmethod
    def _parse_instrument(cls, data: Row) -> m.Instrument:
        return market.delivery_spec(data)

    @staticmethod
    async def _write(args: m.WriteRequest) -> int:
        return await DeliveryOrders(args).run()
