"""Votli public exchange API."""

from typing import TYPE_CHECKING

from votli.core.errors import UnsupportedError
from votli.registry import ALL_VENUES, create_exchange


if TYPE_CHECKING:
    from collections.abc import Mapping

    from votli.core.exchange import Exchange
    from votli.core.registry import ExchangeRegistry
    from votli.exchanges.binance.adapter import Binance
    from votli.exchanges.bitget.adapter import Bitget
    from votli.exchanges.bybit.adapter import Bybit
    from votli.exchanges.gate.adapter import Gate
    from votli.exchanges.htx.adapter import HTX
    from votli.exchanges.kucoin.adapter import KuCoin
    from votli.exchanges.mexc.adapter import MEXC
    from votli.exchanges.okx.adapter import OKX

    REGISTRY: ExchangeRegistry
    PRODUCTS: Mapping[str, Mapping[str, type[Exchange]]]


__version__ = '0.3.0'
__all__ = [
    'ALL_VENUES',
    'HTX',
    'MEXC',
    'OKX',
    'PRODUCTS',
    'REGISTRY',
    'Binance',
    'Bitget',
    'Bybit',
    'Exchange',
    'Gate',
    'KuCoin',
    'UnsupportedError',
    'create_exchange',
]


def __getattr__(name: str) -> object:
    """Resolve public classes individually and materialize aggregate views on demand."""
    if name == 'Exchange':
        from votli.core.exchange import Exchange

        return Exchange
    if name in ('REGISTRY', 'PRODUCTS'):
        from votli.registry import catalog

        registry = catalog()
        return registry if name == 'REGISTRY' else registry.products
    if name in __all__:
        from votli.registry import adapter_for

        return adapter_for(name.lower(), 'usdt_perpetual')
    raise AttributeError(name)


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(__all__))
