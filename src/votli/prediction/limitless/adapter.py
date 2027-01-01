"""Native Limitless prediction contracts."""

from typing import TYPE_CHECKING

from votli import models as m
from votli.exchange import Module, Operation, Registry
from votli.prediction import base
from votli.prediction.limitless import approval, client, market, read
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
    public_rpc: str = approval.HOST
    chain_id: int = approval.CHAIN
    wallet_approval: bool = False
    authentication: str = 'scoped_hmac'
    order_client_lookup: bool = True
    group_positions: bool = False
    delegated_signing: bool = False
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
    get_positions = Operation(read.GetPositions)
    get_permissions = Operation(read.GetPermissions)
    get_balance = Operation(approval.GetBalance)
    check_approval = Operation(approval.CheckApproval)


class Trade(Module):
    _registry = OPERATIONS
    get_order = Operation(read.GetOrder)
    get_open_orders = Operation(read.GetOpenOrders)
    get_fills = Operation(read.GetFills)


class Limitless(base.Prediction):
    name = 'limitless'
    operations = OPERATIONS
    capabilities = Features(
        operations=frozenset(v for group in OPERATIONS.values() for v in group.values()),
        public_reads=frozenset(OPERATIONS['market'].values())
        | {approval.GetBalance, approval.CheckApproval},
    )

    def __init__(self, *, sink: Callable[[Row], None] | None = None):
        super().__init__(sink=sink)
        self.market = Market(self)
        self.account = Account(self)
        self.trade = Trade(self)

    @classmethod
    def network(cls) -> Network:
        return Network(frozenset({client.HOST, approval.HOST}), account=cls.name)

    async def _read(self, req: m.Request) -> Row:
        if isinstance(req, (approval.GetBalance, approval.CheckApproval)):
            return await approval.inspect(req)
        if isinstance(
            req,
            (
                read.GetPermissions,
                read.GetOrder,
                read.GetFills,
                read.GetOpenOrders,
                read.GetPositions,
            ),
        ):
            return await read.read(req)
        return await market.read(req)
