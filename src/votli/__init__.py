"""Votli public exchange API."""

from votli.cex.base import CEX
from votli.core.errors import UnsupportedError
from votli.core.exchange import Exchange
from votli.registry import (
    ALL_VENUES,
    HTX,
    MEXC,
    OKX,
    PRODUCTS,
    REGISTRY,
    SPOT_VENUES,
    VENUES,
    Binance,
    Bitget,
    Bybit,
    Gate,
    KuCoin,
    create_exchange,
)


__version__ = '0.3.0'
__all__ = [
    'ALL_VENUES',
    'CEX',
    'HTX',
    'MEXC',
    'OKX',
    'PRODUCTS',
    'REGISTRY',
    'SPOT_VENUES',
    'VENUES',
    'Binance',
    'Bitget',
    'Bybit',
    'Exchange',
    'Gate',
    'KuCoin',
    'UnsupportedError',
    'create_exchange',
]
