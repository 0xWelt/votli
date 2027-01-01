"""Native ForecastEx prediction contracts."""

from typing import TYPE_CHECKING

from votli.core import models as m
from votli.core.capabilities import Features as BaseFeatures
from votli.core.exchange import Module, Operation, Registry
from votli.core.transport import Network
from votli.prediction import base
from votli.prediction.forecastex import account, client, market, orders, quotes, rules, trade


if TYPE_CHECKING:
    from collections.abc import Callable

    from votli.core.values import Row
    from votli.products.native import Send


OPERATIONS: Registry = {'market': {'get_instrument': m.GetInstrument}}


class Features(BaseFeatures):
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
    unit_required_for_quantity: bool = True
    order_sides: tuple[str, ...] = ('buy',)
    order_assets: tuple[str, ...] = ('OPT',)
    limit_order: bool = True
    market_order: bool = False
    time_in_force: tuple[str, ...] = ('day', 'gtc', 'ioc')
    automatic_reply: bool = False
    public_check: bool = False
    broker_netting: bool = True

    def visible(self, model: type[m.Request], field: str) -> bool:
        return self.supports(model) and field != 'check'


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
    get_trading_rules = Operation(rules.GetTradingRules)
    get_balance = Operation(account.GetBalance)
    get_positions = Operation(account.GetPositions)


class Trade(Module):
    _registry = OPERATIONS
    place_order = Operation(trade.PlaceOrder)
    cancel_order = Operation(trade.CancelOrder)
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

    async def _prepare(self, req: m.Write) -> Row:
        if isinstance(req, (trade.PlaceOrder, trade.CancelOrder)):
            return trade.prepare(req)
        return await super()._prepare(req)

    async def _authorize(self, req: m.Write, plan: Row) -> Send:
        if isinstance(req, (trade.PlaceOrder, trade.CancelOrder)):
            return await trade.authorize(req, plan)
        return await super()._authorize(req, plan)

    async def _read(self, req: m.Request) -> Row:
        if isinstance(req, m.GetTicker):
            return await quotes.ticker(req)
        if isinstance(req, (account.GetPermissions, account.GetPositions, account.GetBalance)):
            return await account.read(req)
        if isinstance(req, rules.GetTradingRules):
            return await rules.inspect(req)
        if isinstance(req, orders.Target):
            return await orders.read(req)
        return await market.read(req)
