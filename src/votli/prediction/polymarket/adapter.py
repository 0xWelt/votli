"""Native Polymarket prediction contracts."""

from typing import TYPE_CHECKING

from votli import models as m
from votli.exchange import Module, Operation, Registry
from votli.prediction import base
from votli.prediction.polymarket import client, data, market, read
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
    position_limit: int = 1000
    signature_types: tuple[int, ...] = (0, 1, 2, 3)
    authentication: str = 'clob_l2'


class Market(Module['Polymarket']):
    _registry = OPERATIONS

    async def get_instrument(self, symbol: str) -> market.Instrument:
        self._exchange.capabilities.require(m.GetInstrument)
        with self._exchange.scope():
            return await market.resolve(symbol)

    get_recent_trades = Operation(data.GetRecentTrades)
    get_events = Operation(market.GetEvents)
    get_event = Operation(base.GetEvent)
    get_instruments = Operation(market.GetInstruments)
    get_order_book = Operation(market.GetOrderBook)
    get_ticker = Operation(market.GetTicker)
    get_resolution = Operation(base.GetResolution)


class Account(Module):
    _registry = OPERATIONS
    get_positions = Operation(data.GetPositions)
    get_permissions = Operation(read.GetPermissions)
    get_balance = Operation(read.GetBalance)


class Trade(Module):
    _registry = OPERATIONS
    get_order = Operation(read.GetOrder)
    get_open_orders = Operation(read.GetOpenOrders)
    get_fills = Operation(read.GetFills)


class Polymarket(base.Prediction):
    name = 'polymarket'
    operations = OPERATIONS
    capabilities = Features(
        operations=frozenset(v for group in OPERATIONS.values() for v in group.values()),
        public_reads=frozenset(OPERATIONS['market'].values()) | {data.GetPositions},
    )

    def __init__(self, *, sink: Callable[[Row], None] | None = None):
        super().__init__(sink=sink)
        self.market = Market(self)
        self.account = Account(self)
        self.trade = Trade(self)

    @classmethod
    def network(cls) -> Network:
        return Network(frozenset({client.GAMMA, client.CLOB, data.HOST}), account=cls.name)

    async def _read(self, req: m.Request) -> Row:
        if isinstance(req, data.Page):
            return await data.read(req)
        if isinstance(req, read.Auth):
            return await read.read(req)
        return await market.read(req)
