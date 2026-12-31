"""USDT linear perpetual contracts on HTX."""

from typing import TYPE_CHECKING

from votli import models as m
from votli.cex.base import Perpetual
from votli.cex.htx import market, read
from votli.cex.htx.client import Client
from votli.cex.htx.read import NativeSettings
from votli.cex.htx.trade import HTXOrders
from votli.cex.runtime import UnsupportedError, emit


if TYPE_CHECKING:
    from votli.cex.common import Row


class HTX(Perpetual):
    name = 'htx'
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
                m.GetPositionMode,
                m.GetLeverage,
                m.GetPositions,
                m.GetOpenAlgoOrders,
                m.GetOpenOrders,
                m.GetOrder,
                m.GetFills,
                m.PlaceOrder,
                m.CancelOrder,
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
        hedge_reduce_only_via='position-side',
        attached_protection=True,
        attached_trigger_types=('last', 'mark'),
        cancel_limit=1,
        trigger_filter=True,
        trailing_filter=True,
        attached_limit_protection=True,
        candle_intervals=tuple(market.INTERVALS),
        candle_limit=1000,
        funding_history_limit=100,
        book_limit=100,
        recent_trades_limit=100,
    )

    normalize_symbol = staticmethod(market.normalize)
    validate_client_id = staticmethod(read.client_id)
    _instrument = staticmethod(market.instrument)
    _instruments = staticmethod(market.instruments)
    _parse_instrument = staticmethod(market.parse)
    _candles = staticmethod(market.candles)
    _trades = staticmethod(market.trades)
    _book = staticmethod(market.book)
    _interest = staticmethod(market.interest)
    _reference = staticmethod(market.reference)
    _funding = staticmethod(market.funding)

    async def _market_read(self, request: m.MarketRead) -> Row:
        result = await super()._market_read(request)
        if isinstance(request, m.GetMarkPrice):
            result.update(markSource='1min_close', timestampKind='bar_open')
        return result

    @staticmethod
    async def _permissions() -> int:
        raise UnsupportedError('get_permissions')

    @staticmethod
    async def _read(args: m.ReadRequest) -> int:
        if isinstance(args, m.GetTicker):
            await market.instrument(args.symbol)
            data = {'data': [await market.ticker(args.symbol)]}
        else:
            data = await read.query(Client(), args)
        emit(venue='htx', action=args.operation, instId=getattr(args, 'symbol', None), **data)
        return 0

    @staticmethod
    async def _write(args: m.WriteRequest) -> int:
        return await HTXOrders(args).run()
