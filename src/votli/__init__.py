"""Votli public exchange API."""

from votli.cex.base import CEX
from votli.cex.binance.adapter import Binance
from votli.cex.bitget.adapter import Bitget
from votli.cex.bybit.adapter import Bybit
from votli.cex.gate.adapter import Gate
from votli.cex.okx.adapter import OKX
from votli.cex.runtime import UnsupportedError


__version__ = '0.1.0'
__all__ = [
    'CEX',
    'OKX',
    'Binance',
    'Bitget',
    'Bybit',
    'Gate',
    'UnsupportedError',
    'create_exchange',
]

VENUES: dict[str, type[CEX]] = {venue.name: venue for venue in (OKX, Binance, Bybit, Bitget, Gate)}


def create_exchange(name: str) -> CEX:
    if name not in VENUES:
        raise UnsupportedError('Unknown venue')
    return VENUES[name]()
