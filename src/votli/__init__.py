"""Votli public exchange API."""

from votli.cex.base import CEX
from votli.cex.binance.adapter import Binance
from votli.cex.okx.adapter import OKX
from votli.cex.runtime import UnsupportedError


__version__ = '0.1.0'
__all__ = ['CEX', 'OKX', 'Binance', 'UnsupportedError', 'create_exchange']

VENUES: dict[str, type[CEX]] = {venue.name: venue for venue in (OKX, Binance)}


def create_exchange(name: str) -> CEX:
    if name not in VENUES:
        raise UnsupportedError('Unknown venue')
    return VENUES[name]()
