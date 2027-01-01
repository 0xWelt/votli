"""Registered trading venues. Product selection never opens a connection."""

from dataclasses import dataclass
from inspect import isabstract
from types import MappingProxyType
from typing import TYPE_CHECKING, Literal, overload

from pydantic.alias_generators import to_snake

from votli import models as m
from votli.cex.base import Derivative
from votli.cex.binance.adapter import Binance, BinanceFutures, BinanceUSDC
from votli.cex.binance.coin import BinanceCoinFutures, BinanceInverse
from votli.cex.binance.options import BinanceOptions
from votli.cex.binance.spot import BinanceSpot
from votli.cex.bitget.adapter import Bitget, BitgetUSDC
from votli.cex.bitget.spot import BitgetSpot
from votli.cex.bybit.adapter import Bybit, BybitCoinFutures, BybitFutures, BybitInverse, BybitUSDC
from votli.cex.bybit.options import BybitOptions
from votli.cex.bybit.spot import BybitSpot
from votli.cex.coinbase.spot import CoinbaseSpot
from votli.cex.gate.adapter import Gate, GateFutures, GateInverse
from votli.cex.gate.options import GateOptions
from votli.cex.gate.spot import GateSpot
from votli.cex.htx.adapter import HTX, HTXFutures
from votli.cex.htx.coin import HTXCoinFutures, HTXInverse
from votli.cex.htx.spot import HTXSpot
from votli.cex.kraken.spot import KrakenSpot
from votli.cex.kucoin.adapter import KuCoin, KuCoinFutures, KuCoinInverse, KuCoinUSDC
from votli.cex.kucoin.spot import KuCoinSpot
from votli.cex.mexc.adapter import MEXC, MEXCUSDC, MEXCInverse
from votli.cex.mexc.spot import MEXCSpot
from votli.cex.okx.adapter import OKX, OKXFutures, OKXInverse
from votli.cex.okx.options import OKXOptions
from votli.cex.okx.spot import OKXSpot
from votli.cex.runtime import UnsupportedError
from votli.cex.spot.base import Spot
from votli.dex.aster.adapter import Aster, AsterSpot
from votli.dex.dydx.adapter import Dydx
from votli.dex.hyperliquid.adapter import Hyperliquid, HyperliquidSpot
from votli.dex.hyperliquid.prediction import HyperliquidOutcomes
from votli.dex.uniswap.adapter import Uniswap
from votli.exchange import Exchange
from votli.prediction.forecastex.adapter import ForecastEx
from votli.prediction.kalshi.adapter import Kalshi
from votli.prediction.limitless.adapter import Limitless
from votli.prediction.opinion.adapter import Opinion
from votli.prediction.polymarket.adapter import Polymarket


if TYPE_CHECKING:
    from collections.abc import Mapping


@dataclass(frozen=True)
class Action:
    module: str
    write: bool


def _index(adapter: type[Exchange], actions: dict[str, Action]) -> None:
    bound = set()
    for module, operations in adapter.operations.items():
        if module not in ('market', 'account', 'trade'):
            raise ValueError(f'Unknown exchange module: {module}')
        for name, model in operations.items():
            action = Action(module, issubclass(model, m.Write))
            if name != to_snake(model.__name__) or actions.setdefault(name, action) != action:
                raise ValueError(f'Conflicting exchange action: {name}')
            bound.add(model)
    if not adapter.capabilities.operations.issubset(bound):
        raise ValueError(f'Unbound capability for {adapter.name}/{adapter.product}')
    for model in adapter.capabilities.public_reads or ():
        if not adapter.capabilities.supports(model) or issubclass(model, m.Write):
            raise ValueError(f'Invalid public read on {adapter.name}/{adapter.product}')


class ExchangeRegistry:
    """One native entry for each (venue, product). Never resolve by display name."""

    def __init__(self, *adapters: type[Exchange]) -> None:
        products: dict[str, dict[str, type[Exchange]]] = {}
        actions: dict[str, Action] = {}
        catalogs: dict[str, set[str]] = {}
        for adapter in adapters:
            if not issubclass(adapter, Exchange) or isabstract(adapter):
                raise TypeError('Only concrete exchanges can be registered')
            by_name = products.setdefault(adapter.product, {})
            if adapter.name in by_name:
                raise ValueError(f'Duplicate exchange route: {adapter.name}/{adapter.product}')
            by_name[adapter.name] = adapter
            _index(adapter, actions)
            catalog = catalogs.setdefault(adapter.product, set())
            for group in adapter.operations.values():
                catalog.update(
                    name for name, model in group.items() if adapter.capabilities.supports(model)
                )
        self.actions = MappingProxyType(actions)
        self.catalogs = MappingProxyType({k: frozenset(v) for k, v in catalogs.items()})
        self.products: Mapping[str, Mapping[str, type[Exchange]]] = MappingProxyType(
            {k: MappingProxyType(group) for k, group in products.items()}
        )
        self.venues = tuple(dict.fromkeys(a.name for a in adapters))

    def action(self, module: str, verb: str) -> Action | None:
        action = self.actions.get(verb.replace('-', '_'))
        return action if action and action.module == module and '_' not in verb else None

    def resolve(self, name: str, product: str) -> type[Exchange]:
        try:
            return self.products[product][name]
        except KeyError:
            raise UnsupportedError('Unknown venue or product', capability='product') from None

    def routes(self, name: str) -> tuple[str, ...]:
        return tuple(product for product, group in self.products.items() if name in group)


REGISTRY = ExchangeRegistry(
    OKX,
    Binance,
    Bybit,
    Bitget,
    Gate,
    MEXC,
    KuCoin,
    HTX,
    OKXSpot,
    BinanceSpot,
    BybitSpot,
    BitgetSpot,
    GateSpot,
    MEXCSpot,
    KuCoinSpot,
    HTXSpot,
    CoinbaseSpot,
    KrakenSpot,
    BinanceUSDC,
    BybitUSDC,
    BitgetUSDC,
    MEXCUSDC,
    KuCoinUSDC,
    OKXInverse,
    BybitInverse,
    MEXCInverse,
    KuCoinInverse,
    GateInverse,
    BinanceInverse,
    HTXInverse,
    OKXFutures,
    BybitCoinFutures,
    KuCoinFutures,
    BinanceCoinFutures,
    HTXCoinFutures,
    BybitFutures,
    BinanceFutures,
    HTXFutures,
    GateFutures,
    OKXOptions,
    BybitOptions,
    BinanceOptions,
    GateOptions,
    Hyperliquid,
    HyperliquidSpot,
    Aster,
    AsterSpot,
    Dydx,
    Uniswap,
    Polymarket,
    Kalshi,
    HyperliquidOutcomes,
    Limitless,
    Opinion,
    ForecastEx,
)
PRODUCTS = REGISTRY.products
ALL_VENUES = REGISTRY.venues
VENUES = {k: v for k, v in PRODUCTS['usdt_perpetual'].items() if issubclass(v, Derivative)}
SPOT_VENUES = {k: v for k, v in PRODUCTS['spot'].items() if issubclass(v, Spot)}


type CEXName = Literal[
    'okx', 'binance', 'bybit', 'bitget', 'gate', 'mexc', 'kucoin', 'htx', 'coinbase', 'kraken'
]


@overload
def create_exchange(
    name: Literal['forecastex'], *, product: Literal['prediction']
) -> ForecastEx: ...


@overload
def create_exchange(name: Literal['opinion'], *, product: Literal['prediction']) -> Opinion: ...


@overload
def create_exchange(name: Literal['limitless'], *, product: Literal['prediction']) -> Limitless: ...


@overload
def create_exchange(name: Literal['kalshi'], *, product: Literal['prediction']) -> Kalshi: ...


@overload
def create_exchange(
    name: Literal['polymarket'], *, product: Literal['prediction']
) -> Polymarket: ...


@overload
def create_exchange(name: Literal['uniswap'], *, product: Literal['swap']) -> Uniswap: ...


@overload
def create_exchange(name: Literal['dydx'], *, product: Literal['usdc_perpetual']) -> Dydx: ...


@overload
def create_exchange(
    name: Literal['aster'], *, product: Literal['spot', 'usdt_perpetual'] = 'usdt_perpetual'
) -> Aster: ...


@overload
def create_exchange(
    name: Literal['hyperliquid'], *, product: Literal['prediction']
) -> HyperliquidOutcomes: ...


@overload
def create_exchange(
    name: Literal['hyperliquid'], *, product: Literal['spot', 'usdc_perpetual']
) -> Hyperliquid: ...


@overload
def create_exchange(name: CEXName, *, product: Literal['spot']) -> Spot: ...


@overload
def create_exchange(
    name: CEXName,
    *,
    product: Literal[
        'usdt_perpetual',
        'usdc_perpetual',
        'coin_perpetual',
        'coin_futures',
        'usdt_futures',
        'option',
    ] = 'usdt_perpetual',
) -> Derivative: ...


@overload
def create_exchange(name: str, *, product: str = 'usdt_perpetual') -> Exchange: ...


def create_exchange(name: str, *, product: str = 'usdt_perpetual') -> Exchange:
    return REGISTRY.resolve(name, product)()
