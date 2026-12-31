"""Bybit unified linear USDT perpetual adapter."""

from votli import models as m
from votli.cex.base import CEX
from votli.cex.bybit import market, read
from votli.cex.bybit.client import Client
from votli.cex.rest import identifier
from votli.cex.runtime import UnsupportedError, emit


class Bybit(CEX):
    name = 'bybit'
    capabilities = m.Capabilities(
        native_unit=m.QuantityUnit.BASE,
        operations=frozenset(
            {
                m.GetInstrument,
                m.GetTicker,
                m.GetPermissions,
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
            }
        ),
        algo_client_lookup=True,
    )
    normalize_symbol = staticmethod(market.normalize)
    validate_order_id = staticmethod(identifier)
    validate_client_id = staticmethod(identifier)
    _instrument = staticmethod(market.instrument)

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
        raise UnsupportedError(args.operation)
