"""dYdX Chain perpetuals. The production Indexer serves read-only observations."""

from typing import TYPE_CHECKING

from votli import models as m
from votli.dex.dydx import indexer, market
from votli.exchange import Module, Operation, Registry
from votli.native import Native
from votli.transport import Network


if TYPE_CHECKING:
    from collections.abc import Callable

    from votli.cex.common import Row


OPERATIONS: Registry = {'market': {'get_instrument': m.GetInstrument}}


class Features(m.Features):
    network: str = 'dydx-mainnet-1'
    native_unit: str = 'base'
    book_limit: int = 100
    candle_intervals: tuple[str, ...] = tuple(market.INTERVALS)
    candle_limit: int = 1000
    recent_trades_limit: int = 1000


class Market(Module['Dydx']):
    _registry = OPERATIONS

    async def get_instrument(self, symbol: str) -> market.Instrument:
        self._exchange.capabilities.require(m.GetInstrument)
        with self._exchange.scope():
            spec, _ = await market.instrument(symbol)
            return spec

    get_instruments = Operation(m.GetInstruments)
    get_ticker = Operation(m.GetTicker)
    get_order_book = Operation(m.GetOrderBook)
    get_recent_trades = Operation(m.GetRecentTrades)
    get_candles = Operation(m.GetCandles)
    get_funding_rate = Operation(market.GetFundingRate)
    get_funding_rate_history = Operation(m.GetFundingRateHistory)
    get_open_interest = Operation(m.GetOpenInterest)


class Account(Module):
    _registry = OPERATIONS


class Trade(Module):
    _registry = OPERATIONS


MARKET = frozenset(
    {
        m.GetInstrument,
        m.GetInstruments,
        m.GetTicker,
        m.GetOrderBook,
        m.GetRecentTrades,
        m.GetCandles,
        market.GetFundingRate,
        m.GetFundingRateHistory,
        m.GetOpenInterest,
    }
)


class Dydx(Native):
    kind = 'dex'
    name = 'dydx'
    product = 'usdc_perpetual'
    operations = OPERATIONS
    capabilities = Features(operations=MARKET)

    def __init__(self, *, sink: Callable[[Row], None] | None = None):
        super().__init__(sink=sink)
        self.market = Market(self)
        self.account = Account(self)
        self.trade = Trade(self)

    @classmethod
    def network(cls) -> Network:
        return Network(frozenset({indexer.HOST}))

    async def _read(self, req: m.Request) -> Row:
        if isinstance(req, m.GetInstruments):
            return await market.catalog(req)
        if isinstance(req, m.Symbol):
            report = await market.read(req)
            if not isinstance(req, m.GetInstrument):
                report['quantityUnit'] = 'base'
            return report
        raise TypeError('Unexpected market query')
