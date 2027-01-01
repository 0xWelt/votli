"""Native Opinion prediction contracts."""

from typing import TYPE_CHECKING

from votli import models as m
from votli.exchange import Module, Operation, Registry
from votli.prediction import base
from votli.prediction.opinion import client, market, read
from votli.transport import Network


if TYPE_CHECKING:
    from collections.abc import Callable

    from votli.cex.common import Row


OPERATIONS: Registry = {'market': {'get_instrument': m.GetInstrument}}


class Features(m.Features):
    market_id: str = 'binary_market_id'
    outcome_id: str = 'decimal_token_id'
    event_id: str = 'categorical_market_id'
    authentication: str = 'apikey'
    chain_id: int = 56
    public_source: str = 'openapi'
    native_unit: str = 'share'
    page_limit: int = 20


class Market(Module['Opinion']):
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
    get_price_history = Operation(market.GetPriceHistory)
    get_resolution = Operation(base.GetResolution)


class Account(Module):
    _registry = OPERATIONS
    get_balance = Operation(read.GetBalance)
    get_positions = Operation(read.GetPositions)


class Trade(Module):
    _registry = OPERATIONS
    get_order = Operation(read.GetOrder)
    get_open_orders = Operation(read.GetOpenOrders)
    get_order_history = Operation(read.GetOrderHistory)
    get_fills = Operation(read.GetFills)


class Opinion(base.Prediction):
    name = 'opinion'
    operations = OPERATIONS
    capabilities = Features(
        operations=frozenset(v for group in OPERATIONS.values() for v in group.values())
    )

    def __init__(self, *, sink: Callable[[Row], None] | None = None):
        super().__init__(sink=sink)
        self.market = Market(self)
        self.account = Account(self)
        self.trade = Trade(self)

    @classmethod
    def network(cls) -> Network:
        return Network(frozenset({client.HOST}), account=cls.name)

    async def _read(self, req: m.Request) -> Row:
        if isinstance(req, (read.GetBalance, read.Page, read.GetOrder)):
            return await read.read(req)
        return await market.read(req)
