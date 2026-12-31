"""Bybit unified linear USDT perpetual adapter."""

from votli import models as m
from votli.cex.base import Perpetual
from votli.cex.bybit import market, read
from votli.cex.bybit.cancel import NativeCancel
from votli.cex.bybit.client import Client
from votli.cex.bybit.close import NativeClose
from votli.cex.bybit.fees import fees
from votli.cex.bybit.settings import NativeSettings
from votli.cex.bybit.trade import BybitOrders
from votli.cex.bybit.trailing import NativeTrailing
from votli.cex.bybit.trigger import NativeTrigger
from votli.cex.rest import identifier
from votli.cex.runtime import emit


class Bybit(Perpetual):
    name = 'bybit'
    settings = NativeSettings
    closing = NativeClose
    cancellation = NativeCancel
    trigger = NativeTrigger
    capabilities = m.Capabilities(
        position_mode_scope='symbol',
        position_mode_reference=False,
        margin_mode_scope='account',
        isolated_hedge_leverage='both-or-side',
        native_unit=m.QuantityUnit.BASE,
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
                m.PlaceOrder,
                m.ClosePosition,
                m.PlaceTrailingStop,
                m.PlaceTriggerOrder,
                m.PlaceBatchOrders,
                m.AmendBatchOrders,
                m.AmendOrder,
                m.CancelOrder,
                m.CancelAllOrders,
                m.PlaceBatchAlgoOrders,
                m.PlaceAlgoOrder,
                m.AmendAlgoOrder,
                m.CancelAlgoOrder,
            }
        ),
        algo_client_lookup=True,
        position_history_kind='closed_pnl',
        candle_intervals=tuple(market.INTERVALS),
        funding_history_limit=200,
        # V5 accepts 20 batch rows but allows only 10 active conditionals per symbol.
        algo_batch_limit=10,
        amend_batch_limit=20,
        trailing_scope='position',
        trailing_callbacks=('distance',),
        trailing_trigger_types=('last',),
        trailing_activation_required=False,
        recent_trades_limit=1000,
        book_limit=1000,
        candle_limit=1000,
        position_modes=('hedge', 'one-way'),
        market_order=True,
        partial_amend=True,
        limit_order=True,
        close_position_method='zero-quantity',
        cancel_all_limit=500,
        cancel_all_kinds=('ordinary', 'algo', 'all'),
        position_limit_protection=True,
        attached_limit_protection=True,
        attached_trigger_types=('last', 'mark'),
        paired_protection='partial',
        trigger_direction='explicit',
        post_only=True,
        reduce_only=True,
        hedge_reduce_only_via='flag',
        time_in_force=('gtc', 'ioc', 'fok'),
        attached_protection=True,
        batch_protection=True,
        oco=True,
        batch_limit=20,
        cancel_limit=20,
    )
    _reference = staticmethod(market.reference)
    _funding = staticmethod(market.funding)
    amend_batch = BybitOrders
    algo_batch = BybitOrders
    trailing = NativeTrailing
    _fees = staticmethod(fees)
    _interest = staticmethod(market.interest)
    _trades = staticmethod(market.trades)
    _book = staticmethod(market.book)
    _candles = staticmethod(market.candles)
    normalize_symbol = staticmethod(market.normalize)
    validate_order_id = staticmethod(identifier)
    validate_client_id = staticmethod(identifier)
    _instrument = staticmethod(market.instrument)
    _instruments = staticmethod(market.instruments)
    _parse_instrument = staticmethod(market.parse_instrument)

    @staticmethod
    async def _permissions() -> int:
        emit(venue='bybit', **await read.permissions(Client()))
        return 0

    @staticmethod
    async def _read(args: m.ReadRequest) -> int:
        if isinstance(args, m.GetTicker):
            await market.instrument(args.symbol)
            result = {'data': [await market.ticker(args.symbol)]}
        else:
            result = await read.query(Client(), args)
        emit(venue='bybit', action=args.action, instId=getattr(args, 'symbol', None), **result)
        return 0

    @staticmethod
    async def _write(args: m.WriteRequest) -> int:
        return await BybitOrders(args).run()

    def validate(self, request: m.Request) -> None:
        super().validate(request)
        if (
            isinstance(request, m.GetPositionHistory)
            and (window := request.window())
            and window[1] - window[0] > 7 * 86_400_000
        ):
            raise ValueError('Bybit closed PnL accepts at most seven days per query')
