from typing import TYPE_CHECKING

from tests.rest_helpers import Wire


if TYPE_CHECKING:
    import pytest

    from votli.core.values import Row

PREFIX = '--venue dydx --product usdc_perpetual '
SYMBOL = 'BTC-USD'
ASSET = ' --symbol ' + SYMBOL
TICK: Row = {
    'clobPairId': '0',
    'ticker': SYMBOL,
    'status': 'ACTIVE',
    'oraclePrice': '91234.55',
    'marketType': 'CROSS',
    'atomicResolution': -10,
    'quantumConversionExponent': -9,
    'tickSize': '1',
    'stepSize': '0.0001',
    'stepBaseQuantums': 1000000,
    'subticksPerTick': 100000,
    'nextFundingRate': '0.00000002840909090909',
    'openInterest': '1.333',
}
META = {'markets': {SYMBOL: TICK}}
DATE = '2026-12-30T12:00:00.123Z'


def connect(monkeypatch: pytest.MonkeyPatch) -> Wire:
    return Wire(monkeypatch, 'dydx', 'indexer.dydx.trade')


ADDRESS = 'dydx1zgfpyysjzgfpyysjzgfpyysjzgfpyysjeqlrew'
HEADER = {'chain_id': 'dydx-mainnet-1', 'height': '120000000', 'time': DATE}
