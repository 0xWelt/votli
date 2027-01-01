"""Hyperliquid native mainnet markets."""

from typing import TYPE_CHECKING

from votli import models as m
from votli.dex.hyperliquid import market
from votli.dex.hyperliquid.client import NETWORK
from votli.exchange import Module, Operation, Registry
from votli.native import Native


if TYPE_CHECKING:
    from collections.abc import Callable

    from votli.cex.common import Row
    from votli.transport import Network


OPERATIONS: Registry = {'market': {'get_instrument': m.GetInstrument}}


class Features(m.Features):
    network: str = 'mainnet'
    native_unit: str = 'base'
    book_limit: int = 20


class Market(Module['Hyperliquid']):
    _registry = OPERATIONS

    async def get_instrument(self, symbol: str) -> market.Instrument:
        self._exchange.capabilities.require(m.GetInstrument)
        with self._exchange.scope():
            return market.resolve(await market.instruments(cash=self._exchange.cash), symbol)

    get_instruments = Operation(market.GetInstruments)
    get_order_book = Operation(m.GetOrderBook)
    get_ticker = Operation(m.GetTicker)
    get_mark_price = Operation(m.GetMarkPrice)
    get_funding_rate = Operation(market.GetFundingRate)
    get_open_interest = Operation(m.GetOpenInterest)


class Account(Module):
    _registry = OPERATIONS


class Trade(Module):
    _registry = OPERATIONS


SHARED = frozenset(
    {m.GetInstrument, market.GetInstruments, m.GetOrderBook, m.GetTicker, m.GetMarkPrice}
)


class Hyperliquid(Native):
    kind = 'dex'
    name = 'hyperliquid'
    product = 'usdc_perpetual'
    operations = OPERATIONS
    capabilities = Features(operations=SHARED | {market.GetFundingRate, m.GetOpenInterest})

    def __init__(self, *, sink: Callable[[Row], None] | None = None):
        super().__init__(sink=sink)
        self.market = Market(self)
        self.account = Account(self)
        self.trade = Trade(self)

    @property
    def cash(self) -> bool:
        return self.product == 'spot'

    @classmethod
    def network(cls) -> Network:
        return NETWORK

    async def _read(self, req: m.Request) -> Row:
        if isinstance(req, market.GetInstruments):
            markets = await market.instruments(cash=self.cash)
            items = [
                v.model_dump(mode='json')
                for v in markets.values()
                if not v.delisted
                and (not req.base or req.base.casefold() == v.base.casefold())
                and (not req.search or req.search.casefold() in v.symbol.casefold())
            ]
            return {'data': items}
        if isinstance(req, m.GetInstrument):
            return (await self.market.get_instrument(req.symbol)).model_dump(mode='json')
        if isinstance(req, m.GetOrderBook):
            return await market.book(req, cash=self.cash)
        if isinstance(req, (m.GetTicker, m.GetMarkPrice, market.GetFundingRate, m.GetOpenInterest)):
            data = await market.context(req.symbol, cash=self.cash)
            if isinstance(req, m.GetTicker):
                return data
            field = (
                'markPx'
                if isinstance(req, m.GetMarkPrice)
                else 'openInterest'
                if isinstance(req, m.GetOpenInterest)
                else 'funding'
            )
            if field not in data:
                raise ValueError('Missing native market field')
            return {'instId': req.symbol, field: data[field]}
        raise ValueError('Unknown market read')


class HyperliquidSpot(Hyperliquid):
    product = 'spot'
    capabilities = Features(operations=SHARED)
