"""Native Bitget USDT perpetual adapter."""

from votli import models as m
from votli.cex.base import Perpetual
from votli.cex.bitget import market, read
from votli.cex.bitget.cancel import NativeCancel
from votli.cex.bitget.capacity import max_size
from votli.cex.bitget.client import Client
from votli.cex.bitget.close import NativeClose
from votli.cex.bitget.fees import fees
from votli.cex.bitget.settings import NativeSettings
from votli.cex.bitget.trade import BitgetOrders
from votli.cex.bitget.trailing import NativeTrailing
from votli.cex.bitget.trigger import NativeTrigger
from votli.cex.rest import identifier
from votli.cex.runtime import emit


class Bitget(Perpetual):
    name = 'bitget'
    settings = NativeSettings
    closing = NativeClose
    cancellation = NativeCancel
    trigger = NativeTrigger
    capabilities = m.Capabilities(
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
                m.GetMaxOrderSize,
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
                m.AmendOrder,
                m.CancelOrder,
                m.CancelAllOrders,
                m.PlaceAlgoOrder,
                m.AmendAlgoOrder,
                m.CancelAlgoOrder,
            }
        ),
        position_history_kind='position_history',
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
    _trades = staticmethod(market.trades)
    _book = staticmethod(market.book)
    _candles = staticmethod(market.candles)
    normalize_symbol = staticmethod(market.normalize)
    validate_client_id = staticmethod(identifier)
    _instrument = staticmethod(market.instrument)
    _instruments = staticmethod(market.instruments)
    _parse_instrument = staticmethod(market.parse_instrument)

    @staticmethod
    async def _permissions() -> int:
        emit(venue='bitget', **await read.permissions(Client()))
        return 0

    @staticmethod
    async def _read(args: m.ReadRequest) -> int:
        if isinstance(args, m.GetTicker):
            await market.instrument(args.symbol)
            result = {'data': [await market.ticker(args.symbol)]}
        else:
            result = await read.query(Client(), args)
        emit(venue='bitget', action=args.action, instId=getattr(args, 'symbol', None), **result)
        return 0

    @staticmethod
    async def _write(args: m.WriteRequest) -> int:
        return await BitgetOrders(args).run()
