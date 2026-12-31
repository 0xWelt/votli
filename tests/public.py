"""Public market fixtures for adapter tests."""

from typing import TYPE_CHECKING

from tests import test_bitget, test_bybit, test_gate
from tests.binance_fixtures import product
from tests.helpers import ID, PRODUCT
from tests.rest_helpers import Wire
from tests.test_catalog import HOSTS


if TYPE_CHECKING:
    import pytest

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
            'bybit': test_bybit.page(test_bybit.PRODUCT),
            'bitget': test_bitget.reply([test_bitget.PRODUCT]),
            'gate': test_gate.PRODUCT,
        }[venue]
    )
    return wire
