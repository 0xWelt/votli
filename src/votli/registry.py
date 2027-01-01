"""Registered trading venues. Product selection never opens a connection."""

from typing import TYPE_CHECKING, Literal, overload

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
from votli.cex.spot.base import Spot
from votli.core.registry import ExchangeRegistry
from votli.dex.aster.adapter import Aster, AsterSpot
from votli.dex.dydx.adapter import Dydx
from votli.dex.hyperliquid.adapter import Hyperliquid, HyperliquidSpot
from votli.dex.hyperliquid.prediction import HyperliquidOutcomes
from votli.dex.uniswap.adapter import Uniswap
from votli.prediction.forecastex.adapter import ForecastEx
from votli.prediction.kalshi.adapter import Kalshi
from votli.prediction.limitless.adapter import Limitless
from votli.prediction.opinion.adapter import Opinion
from votli.prediction.polymarket.adapter import Polymarket


if TYPE_CHECKING:
    from votli.core.exchange import Exchange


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
