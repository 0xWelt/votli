"""Votli public exchange API."""

from typing import TYPE_CHECKING, Literal, overload

from votli.cex.base import CEX, Derivative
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
from votli.exchange import Exchange


if TYPE_CHECKING:
    from collections.abc import Mapping

    from votli.cex.spot.base import Spot


__version__ = '0.2.0'
__all__ = [
    'CEX',
    'HTX',
    'MEXC',
    'OKX',
    'Binance',
    'Bitget',
    'Bybit',
    'Exchange',
    'Gate',
    'KuCoin',
    'UnsupportedError',
    'create_exchange',
]

VENUES: dict[str, type[Derivative]] = {
    venue.name: venue for venue in (OKX, Binance, Bybit, Bitget, Gate, MEXC, KuCoin, HTX)
}


SPOT_VENUES: dict[str, type[Spot]] = {
    venue.name: venue
    for venue in (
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
    )
}
PRODUCTS: Mapping[str, Mapping[str, type[CEX]]] = {
    'usdt_perpetual': VENUES,
    'spot': SPOT_VENUES,
    'usdc_perpetual': {
        v.name: v for v in (BinanceUSDC, BybitUSDC, BitgetUSDC, MEXCUSDC, KuCoinUSDC)
    },
    'coin_perpetual': {
        v.name: v
        for v in (
            OKXInverse,
            BybitInverse,
            MEXCInverse,
            KuCoinInverse,
            GateInverse,
            BinanceInverse,
            HTXInverse,
        )
    },
    'coin_futures': {
        v.name: v
        for v in (OKXFutures, BybitCoinFutures, KuCoinFutures, BinanceCoinFutures, HTXCoinFutures)
    },
    'usdt_futures': {v.name: v for v in (BybitFutures, BinanceFutures, HTXFutures, GateFutures)},
    'option': {v.name: v for v in (OKXOptions, BybitOptions, BinanceOptions, GateOptions)},
}
ALL_VENUES = tuple(dict.fromkeys(name for group in PRODUCTS.values() for name in group))


@overload
def create_exchange(name: str, *, product: Literal['spot']) -> Spot: ...


@overload
def create_exchange(
    name: str,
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


def create_exchange(name: str, *, product: str = 'usdt_perpetual') -> CEX:
    if product not in PRODUCTS or name not in PRODUCTS[product]:
        raise UnsupportedError('Unknown venue or product')
    return PRODUCTS[product][name]()
