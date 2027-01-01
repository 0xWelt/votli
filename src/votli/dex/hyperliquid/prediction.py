"""The Hyperliquid prediction product shares its network with spot and perpetuals."""

from typing import TYPE_CHECKING

from votli import models as m
from votli.dex.hyperliquid import outcomes
from votli.dex.hyperliquid.client import NETWORK
from votli.exchange import Module, Operation, Registry
from votli.prediction import base


if TYPE_CHECKING:
    from collections.abc import Callable

    from votli.cex.common import Row
    from votli.transport import Network


OPERATIONS: Registry = {'market': {'get_instrument': m.GetInstrument}}


class Features(m.Features):
    market_id: str = 'outcome'
    outcome_id: str = 'side_index'
    book_limit: int = 20
    network: str = 'mainnet'
    native_unit: str = 'base'


class Market(Module['HyperliquidOutcomes']):
    _registry = OPERATIONS

    async def get_instrument(self, symbol: str) -> outcomes.Instrument:
        self._exchange.capabilities.require(m.GetInstrument)
        with self._exchange.scope():
            return (await outcomes.catalog()).resolve(symbol)

    get_events = Operation(outcomes.GetEvents)
    get_event = Operation(base.GetEvent)
    get_resolution = Operation(base.GetResolution)
    get_instruments = Operation(outcomes.GetInstruments)
    get_ticker = Operation(outcomes.GetTicker)
    get_order_book = Operation(outcomes.GetOrderBook)


class Account(Module):
    _registry = OPERATIONS


class Trade(Module):
    _registry = OPERATIONS


class HyperliquidOutcomes(base.Prediction):
    name = 'hyperliquid'
    operations = OPERATIONS
    capabilities = Features(operations=frozenset(OPERATIONS['market'].values()))

    def __init__(self, *, sink: Callable[[Row], None] | None = None):
        super().__init__(sink=sink)
        self.market = Market(self)
        self.account = Account(self)
        self.trade = Trade(self)

    @classmethod
    def network(cls) -> Network:
        return NETWORK

    async def _read(self, req: m.Request) -> Row:
        return await outcomes.read(req)
