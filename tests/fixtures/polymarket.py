import json
from typing import TYPE_CHECKING

from votli.auth import profiles

from tests.rest_helpers import Wire


if TYPE_CHECKING:
    import pytest

    from votli.core.values import Row

PREFIX = '--venue polymarket --product prediction '
MARKET = PREFIX + 'market '
KEY = ' --symbol 27'
CONDITION = '0x' + '12' * 32
LEGACY = str(2**250)
ASSET = str(2**249)
OUTCOME = ' --outcome ' + ASSET
RECORD: Row = {
    'id': '27',
    'version': 'v2',
    'conditionId': CONDITION,
    'positionIds': [ASSET, '42'],
    'clobTokenIds': json.dumps([LEGACY, '14']),
    'question': 'Which direction?',
    'outcomes': '["Up","Down"]',
    'outcomePrices': '["0.4","0.6"]',
    'negRisk': False,
    'active': True,
    'closed': False,
    'acceptingOrders': True,
    'enableOrderBook': True,
    'orderPriceMinTickSize': 0.01,
    'orderMinSize': 5,
    'resolutionStatus': 'active',
    'umaResolutionStatus': 'disputed',
    'description': 'Based on the close.',
}
BID = {'price': '0.41', 'size': '8.25'}
ASK = {'price': '0.61', 'size': '9'}
BOOK: Row = {
    'market': CONDITION,
    'asset_id': ASSET,
    'version': 'v2',
    'neg_risk': False,
    'timestamp': '1798776800000',
    'bids': [{'price': '0.1', 'size': '1'}, BID],
    'asks': [{'price': '0.9', 'size': '5'}, ASK],
    'tick_size': '0.01',
    'min_order_size': '5',
    'last_trade_price': '0.44',
}


def connect(monkeypatch: pytest.MonkeyPatch) -> Wire:
    return Wire(
        monkeypatch,
        'polymarket',
        'gamma-api.polymarket.com',
        'clob.polymarket.com',
        'data-api.polymarket.com',
        'polymarket.com',
    )


SIGNER = '0x' + '10' * 20
OTHER = '0x' + 'ab' * 20
OID = '0x' + 'cd' * 32
USER = ' --signer ' + SIGNER
SCOPE = USER + ' --maker ' + SIGNER + KEY
SECRET = 'ZmFrZS1zZWNyZXQ='
LIVE: Row = {
    'id': OID,
    'maker_address': SIGNER,
    'asset_id': ASSET,
    'market': CONDITION,
    'original_size': '10',
    'size_matched': '3.5',
    'side': 'BUY',
    'price': '0.41',
    'status': 'LIVE',
    'owner': 'private',
}


def login(api: Wire) -> None:
    profiles.save(api.venue, lambda: ('fake-key', SECRET, 'fake-pass'))
