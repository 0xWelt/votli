"""Native Polymarket prediction contracts."""

from typing import TYPE_CHECKING

from votli import models as m
from votli.exchange import Module, Operation, Registry
from votli.prediction import base
from votli.prediction.polymarket import client, market
from votli.transport import Network


if TYPE_CHECKING:
    from collections.abc import Callable

    from votli.cex.common import Row


OPERATIONS: Registry = {'market': {'get_instrument': m.GetInstrument}}


class Features(m.Features):
    market_id: str = 'gamma'
    outcome_id: str = 'decimal_asset_id'
    protocols: tuple[str, ...] = ('v1', 'v2')
    native_unit: str = 'share'
    page_limit: int = 100


class Market(Module['Polymarket']):
    _registry = OPERATIONS

    async def get_instrument(self, symbol: str) -> market.Instrument:
        self._exchange.capabilities.require(m.GetInstrument)
        with self._exchange.scope():
            return await market.resolve(symbol)

    get_events = Operation(market.GetEvents)
    get_event = Operation(base.GetEvent)
    get_instruments = Operation(market.GetInstruments)
    get_order_book = Operation(market.GetOrderBook)
    get_ticker = Operation(market.GetTicker)
    get_resolution = Operation(base.GetResolution)


class Account(Module):
    _registry = OPERATIONS


class Trade(Module):
    _registry = OPERATIONS


class Polymarket(base.Prediction):
    name = 'polymarket'
    operations = OPERATIONS
    capabilities = Features(operations=frozenset(OPERATIONS['market'].values()))

    def __init__(self, *, sink: Callable[[Row], None] | None = None):
        super().__init__(sink=sink)
        self.market = Market(self)
        self.account = Account(self)
        self.trade = Trade(self)

    @classmethod
    def network(cls) -> Network:
        return Network(frozenset({client.GAMMA, client.CLOB}))

    async def _read(self, req: m.Request) -> Row:
        return await market.read(req)
