"""USDT linear perpetual contracts on MEXC."""

from votli import models as m
from votli.cex.base import Perpetual
from votli.cex.mexc import market, read
from votli.cex.mexc.client import Client
from votli.cex.mexc.settings import NativeSettings
from votli.cex.mexc.trade import MEXCOrders
from votli.cex.runtime import client_id, emit


class MEXC(Perpetual):
    name = 'mexc'
    settings = NativeSettings
    capabilities = m.Capabilities(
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
                m.GetLeverage,
                m.GetPositions,
                m.GetOpenAlgoOrders,
                m.GetOpenOrders,
                m.GetOrder,
                m.GetFills,
                m.PlaceOrder,
                m.CancelOrder,
                m.AmendOrder,
            }
        ),
        native_unit=m.QuantityUnit.CONTRACT,
        position_mode_scope='product',
        position_modes=('hedge', 'one-way'),
        market_order=True,
        limit_order=True,
        post_only=True,
        time_in_force=('gtc', 'ioc', 'fok'),
        reduce_only=True,
        hedge_reduce_only_via='trade-side',
        attached_protection=True,
        attached_trigger_types=('last', 'mark'),
        cancel_limit=50,
        candle_intervals=tuple(market.INTERVALS),
        candle_limit=1000,
        funding_history_limit=1000,
        book_limit=100,
        recent_trades_limit=100,
    )

    normalize_symbol = staticmethod(market.normalize)
    validate_client_id = staticmethod(client_id)
    _instrument = staticmethod(market.instrument)
    _instruments = staticmethod(market.instruments)
    _parse_instrument = staticmethod(market.parse)
    _candles = staticmethod(market.candles)
    _trades = staticmethod(market.trades)
    _book = staticmethod(market.book)
    _interest = staticmethod(market.interest)
    _reference = staticmethod(market.reference)
    _funding = staticmethod(market.funding)
    _fees = staticmethod(read.fees)

    @staticmethod
    async def _permissions() -> int:
        emit(venue='mexc', **await read.permissions(Client()))
        return 0

    @staticmethod
    async def _read(args: m.ReadRequest) -> int:
        if isinstance(args, m.GetTicker):
            await market.instrument(args.symbol)
            data = {'data': [await market.ticker(args.symbol)]}
        else:
            data = await read.query(Client(), args)
        emit(venue='mexc', action=args.operation, instId=getattr(args, 'symbol', None), **data)
        return 0

    @staticmethod
    async def _write(args: m.WriteRequest) -> int:
        return await MEXCOrders(args).run()
