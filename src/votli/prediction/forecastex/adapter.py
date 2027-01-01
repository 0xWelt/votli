"""Native ForecastEx prediction contracts."""

from typing import TYPE_CHECKING

from votli import models as m
from votli.exchange import Module, Operation, Registry
from votli.prediction import base
from votli.prediction.forecastex import account, client, market, orders, quotes
from votli.transport import Network


if TYPE_CHECKING:
    from collections.abc import Callable

    from votli.cex.common import Row


OPERATIONS: Registry = {'market': {'get_instrument': m.GetInstrument}}


class Features(m.Features):
    broker: str = 'ibkr'
    authentication: str = 'ibkr_sso_bearer'
    brokerage_session_required: bool = True
    market_id: str = 'contract_conid'
    outcome_id: str = 'contract_conid'
    event_id: str = 'underlying_conid'
    snapshot_scope: str = 'subscription'
    account_scope: str = 'selected'
    cash_scope: str = 'brokerage_usd'
    history_scope: str = 'today'
    history_limit: int = 1000
    execution_days: int = 7
    order_client_lookup: bool = True
    native_unit: str = 'contract'


class Market(Module['ForecastEx']):
    _registry = OPERATIONS

    async def get_instrument(self, symbol: str) -> market.Instrument:
        self._exchange.capabilities.require(m.GetInstrument)
        with self._exchange.scope():
            return await market.resolve(client.Session.load(), symbol)

    get_ticker = Operation(m.GetTicker)
    get_events = Operation(market.GetEvents)
    get_event = Operation(base.GetEvent)
    get_instruments = Operation(market.GetInstruments)
    get_contract_rules = Operation(market.GetContractRules)
    get_trading_schedule = Operation(market.GetTradingSchedule)


class Account(Module):
    _registry = OPERATIONS
    get_permissions = Operation(account.GetPermissions)
    get_balance = Operation(account.GetBalance)
    get_positions = Operation(account.GetPositions)


class Trade(Module):
    _registry = OPERATIONS
    get_order = Operation(orders.GetOrder)
    get_order_history = Operation(orders.GetOrderHistory)
    get_open_orders = Operation(orders.GetOpenOrders)
    get_fills = Operation(orders.GetFills)


class ForecastEx(base.Prediction):
    name = 'forecastex'
    operations = OPERATIONS
    capabilities = Features(
        public_reads=frozenset(),
        operations=frozenset(v for group in OPERATIONS.values() for v in group.values()),
    )

    def __init__(self, *, sink: Callable[[Row], None] | None = None):
        super().__init__(sink=sink)
        self.market = Market(self)
        self.account = Account(self)
        self.trade = Trade(self)

    @classmethod
    def network(cls) -> Network:
        return Network(
            frozenset({client.HOST}),
            account=cls.name,
            min_interval=0.105,
            path_intervals=(
                (client.PREFIX + '/portfolio/accounts', 5.01),
                (client.PREFIX + '/iserver/account/orders', 5.01),
                (client.PREFIX + '/iserver/account/trades', 5.01),
            ),
        )

    async def _read(self, req: m.Request) -> Row:
        if isinstance(req, m.GetTicker):
            return await quotes.ticker(req)
        if isinstance(req, (account.GetPermissions, account.GetPositions, account.GetBalance)):
            return await account.read(req)
        if isinstance(req, orders.Target):
            return await orders.read(req)
        return await market.read(req)
