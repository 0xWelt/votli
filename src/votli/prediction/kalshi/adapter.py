"""Native Kalshi prediction contracts."""

from typing import TYPE_CHECKING

from votli import models as m
from votli.exchange import Module, Operation, Registry
from votli.prediction import base
from votli.prediction.kalshi import client, market
from votli.transport import Network


if TYPE_CHECKING:
    from collections.abc import Callable

    from votli.cex.common import Row


OPERATIONS: Registry = {'market': {'get_instrument': m.GetInstrument}}


class Features(m.Features):
    market_id: str = 'ticker'
    native_unit: str = 'contract'
    price_unit: str = 'USD'
    book_sides: tuple[str, ...] = ('yes_bids', 'no_bids')
    book_limit: int = 100
    page_limit: int = 1000
    event_page_limit: int = 200


class Market(Module['Kalshi']):
    _registry = OPERATIONS

    async def get_instrument(self, symbol: str) -> market.Instrument:
        self._exchange.capabilities.require(m.GetInstrument)
        with self._exchange.scope():
            return market.instrument(await market.resolve(symbol))

    get_events = Operation(market.GetEvents)
    get_event = Operation(base.GetEvent)
    get_instruments = Operation(market.GetInstruments)
    get_order_book = Operation(m.GetOrderBook)
    get_ticker = Operation(m.GetTicker)
    get_open_interest = Operation(m.GetOpenInterest)
    get_recent_trades = Operation(market.GetRecentTrades)
    get_resolution = Operation(market.GetResolution)


class Account(Module):
    _registry = OPERATIONS


class Trade(Module):
    _registry = OPERATIONS


class Kalshi(base.Prediction):
    name = 'kalshi'
    operations = OPERATIONS
    capabilities = Features(operations=frozenset(OPERATIONS['market'].values()))

    def __init__(self, *, sink: Callable[[Row], None] | None = None):
        super().__init__(sink=sink)
        self.market = Market(self)
        self.account = Account(self)
        self.trade = Trade(self)

    @classmethod
    def network(cls) -> Network:
        return Network(frozenset({client.HOST}))

    async def _read(self, req: m.Request) -> Row:
        return await market.read(req)
