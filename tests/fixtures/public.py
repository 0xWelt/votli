"""Public market fixtures for adapter tests."""

from typing import TYPE_CHECKING

from tests.fixtures import bitget, bybit, gate
from tests.fixtures.binance import product
from tests.helpers import ID, PRODUCT
from tests.rest_helpers import Wire


if TYPE_CHECKING:
    import pytest

HOSTS = {
    'okx': 'openapi.okx.com',
    'binance': 'fapi.binance.com',
    'bybit': 'api.bybit.com',
    'gate': 'api.gateio.ws',
    'bitget': 'api.bitget.com',
}

SYMBOLS = {
    'okx': ID,
    'binance': 'BTCUSDT',
    'bybit': 'BTCUSDT',
    'bitget': 'BTCUSDT',
    'gate': 'ETH_USDT',
}


def public(monkeypatch: pytest.MonkeyPatch, venue: str) -> Wire:
    wire = Wire(monkeypatch, venue, HOSTS[venue])
    wire.reply(
        {
            'okx': {'code': '0', 'data': [PRODUCT]},
            'binance': {'symbols': [product()]},
            'bybit': bybit.page(bybit.PRODUCT),
            'bitget': bitget.reply([bitget.PRODUCT]),
            'gate': gate.PRODUCT,
        }[venue]
    )
    return wire
