"""Registered trading venues. Product selection never opens a connection."""

from typing import TYPE_CHECKING, Literal, overload

from votli.core.registry import ExchangeRegistry
from votli.exchanges.aster.adapter import Aster, AsterSpot
from votli.exchanges.binance.adapter import Binance, BinanceFutures, BinanceUSDC
from votli.exchanges.binance.coin import BinanceCoinFutures, BinanceInverse
from votli.exchanges.binance.options import BinanceOptions
from votli.exchanges.binance.spot import BinanceSpot
from votli.exchanges.bitget.adapter import Bitget, BitgetUSDC
from votli.exchanges.bitget.spot import BitgetSpot
from votli.exchanges.bybit.adapter import (
    Bybit,
    BybitCoinFutures,
    BybitFutures,
    BybitInverse,
    BybitUSDC,
)
from votli.exchanges.bybit.options import BybitOptions
from votli.exchanges.bybit.spot import BybitSpot
from votli.exchanges.coinbase.spot import CoinbaseSpot
from votli.exchanges.dydx.adapter import Dydx
from votli.exchanges.forecastex.adapter import ForecastEx
from votli.exchanges.gate.adapter import Gate, GateFutures, GateInverse
from votli.exchanges.gate.options import GateOptions
from votli.exchanges.gate.spot import GateSpot
from votli.exchanges.htx.adapter import HTX, HTXFutures
from votli.exchanges.htx.coin import HTXCoinFutures, HTXInverse
from votli.exchanges.htx.spot import HTXSpot
from votli.exchanges.hyperliquid.adapter import Hyperliquid, HyperliquidSpot
from votli.exchanges.hyperliquid.prediction import HyperliquidOutcomes
from votli.exchanges.kalshi.adapter import Kalshi
from votli.exchanges.kraken.spot import KrakenSpot
from votli.exchanges.kucoin.adapter import KuCoin, KuCoinFutures, KuCoinInverse, KuCoinUSDC
from votli.exchanges.kucoin.spot import KuCoinSpot
from votli.exchanges.limitless.adapter import Limitless
from votli.exchanges.mexc.adapter import MEXC, MEXCUSDC, MEXCInverse
from votli.exchanges.mexc.spot import MEXCSpot
from votli.exchanges.okx.adapter import OKX, OKXFutures, OKXInverse
from votli.exchanges.okx.options import OKXOptions
from votli.exchanges.okx.spot import OKXSpot
from votli.exchanges.opinion.adapter import Opinion
from votli.exchanges.polymarket.adapter import Polymarket
from votli.exchanges.uniswap.adapter import Uniswap


if TYPE_CHECKING:
    from votli.core.exchange import Exchange
    from votli.products.derivatives.base import Derivative
    from votli.products.spot.base import Spot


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
type DerivativeVenue = Literal['okx', 'binance', 'bybit', 'bitget', 'gate', 'mexc', 'kucoin', 'htx']
type CashVenue = Literal[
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
def create_exchange(name: CashVenue, *, product: Literal['spot']) -> Spot: ...


@overload
def create_exchange(
    name: DerivativeVenue,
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
