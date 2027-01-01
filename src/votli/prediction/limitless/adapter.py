"""Native Limitless prediction contracts."""

from typing import TYPE_CHECKING

from votli import models as m
from votli.exchange import Module, Operation, Registry
from votli.prediction import base
from votli.prediction.limitless import client, market
from votli.transport import Network


if TYPE_CHECKING:
    from collections.abc import Callable

    from votli.cex.common import Row


OPERATIONS: Registry = {'market': {'get_instrument': m.GetInstrument}}


class Features(m.Features):
    market_id: str = 'exact_slug'
    outcome_id: str = 'clob_token_id'
    network: str = 'base'
    book_sides: tuple[str, ...] = ('yes',)
    book_quantity_unit: str = 'raw'
    page_limit: int = 25
    market_models: tuple[str, ...] = ('clob', 'amm')


class Market(Module['Limitless']):
    _registry = OPERATIONS

    async def get_instrument(self, symbol: str) -> market.Instrument:
        self._exchange.capabilities.require(m.GetInstrument)
        with self._exchange.scope():
            return market.instrument(await market.resolve(symbol))

    resolve_series = Operation(market.ResolveSeries)
    get_timeline = Operation(market.GetTimeline)
    get_events = Operation(market.GetEvents)
    get_event = Operation(base.GetEvent)
    get_instruments = Operation(market.GetInstruments)
    get_order_book = Operation(m.GetOrderBook)
    get_ticker = Operation(m.GetTicker)
    get_resolution = Operation(base.GetResolution)


class Account(Module):
    _registry = OPERATIONS


class Trade(Module):
    _registry = OPERATIONS


class Limitless(base.Prediction):
    name = 'limitless'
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
