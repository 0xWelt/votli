"""Aster spot and USDT perpetuals use separate V3 networks."""

from typing import TYPE_CHECKING

from votli import models as m
from votli.dex.aster import client, market, read
from votli.dex.aster.auth import Auth
from votli.exchange import Module, Operation, Registry
from votli.native import Native
from votli.transport import Network


if TYPE_CHECKING:
    from collections.abc import Callable

    from votli.cex.common import Row

OPERATIONS: Registry = {'market': {'get_instrument': m.GetInstrument}}


class Features(m.Features):
    network: str = 'mainnet'
    api_version: int = 3
    signature: str = 'external_eip712'
    nonce_unit: str = 'microsecond'
    account_scope: str = 'user_and_signer'
    order_client_lookup: bool = True
    native_unit: str = 'base'
    book_depths: tuple[int, ...] = market.DEPTHS
    candle_intervals: tuple[str, ...] = market.INTERVALS
    candle_limit: int = 1500
    recent_trades_limit: int = 1000


class Market(Module['Aster']):
    _registry = OPERATIONS

    async def get_instrument(self, symbol: str) -> market.Instrument:
        self._exchange.capabilities.require(m.GetInstrument)
        with self._exchange.scope():
            return await market.instrument(symbol, cash=self._exchange.cash)

    get_instruments = Operation(m.GetInstruments)
    get_order_book = Operation(m.GetOrderBook)
    get_ticker = Operation(m.GetTicker)
    get_recent_trades = Operation(m.GetRecentTrades)
    get_candles = Operation(m.GetCandles)
    get_funding_rate = Operation(m.GetFundingRate)
    get_funding_rate_history = Operation(m.GetFundingRateHistory)
    get_mark_price = Operation(m.GetMarkPrice)
    get_index_price = Operation(m.GetIndexPrice)


class Account(Module):
    _registry = OPERATIONS
    get_balance = Operation(read.GetBalance)
    get_positions = Operation(read.GetPositions)
    get_position_mode = Operation(read.GetPositionMode)


class Trade(Module):
    _registry = OPERATIONS
    get_order = Operation(read.GetOrder)
    get_open_orders = Operation(read.GetOpenOrders)
    get_fills = Operation(read.GetFills)


CASH = frozenset(
    {
        m.GetInstrument,
        m.GetInstruments,
        m.GetOrderBook,
        m.GetTicker,
        m.GetRecentTrades,
        m.GetCandles,
        read.GetBalance,
        read.GetOrder,
        read.GetOpenOrders,
        read.GetFills,
    }
)
PERP = CASH | {
    read.GetPositions,
    read.GetPositionMode,
    m.GetFundingRate,
    m.GetFundingRateHistory,
    m.GetMarkPrice,
    m.GetIndexPrice,
}


class Aster(Native):
    kind = 'dex'
    name = 'aster'
    product = 'usdt_perpetual'
    operations = OPERATIONS
    capabilities = Features(operations=PERP)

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
        return Network(frozenset({client.host(cash=cls.product == 'spot')}))

    async def _read(self, req: m.Request) -> Row:
        if isinstance(req, Auth):
            return await read.read(req, cash=self.cash)
        if isinstance(req, m.GetInstruments):
            data = [
                market.parse(item, cash=self.cash).model_dump(mode='json')
                for item in await market.universe(cash=self.cash)
                if (
                    not req.base
                    or market.token(item.get('baseAsset')).casefold() == req.base.casefold()
                )
                and (
                    not req.search
                    or req.search.casefold() in market.token(item.get('symbol')).casefold()
                )
            ]
            return {'data': data}
        if not isinstance(req, m.Symbol):
            raise TypeError('Expected a validated market request')
        spec = await self.market.get_instrument(req.symbol)
        if isinstance(req, m.GetInstrument):
            return spec.model_dump(mode='json')
        return (await market.read(req, spec, cash=self.cash)) | {'quantityUnit': 'base'}


class AsterSpot(Aster):
    product = 'spot'
    capabilities = Features(operations=CASH)
