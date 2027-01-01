"""Synthetic execution strategy IDs and native parent responses."""

import base64
from typing import TYPE_CHECKING

from votli.auth import profiles

from tests.fixtures.public import HOSTS
from tests.rest_helpers import Wire


if TYPE_CHECKING:
    import pytest

    from votli.core.values import Row


BYID = '119b6211-2611-461b-be5e-5ac557099e82'
KRID = 'ASPBVCI-6MKBA-QE4VF6'
CID = 'a' * 32
OK: Row = {
    'algoId': '123',
    'algoClOrdId': CID,
    'ordType': 'twap',
    'instType': 'SWAP',
    'instId': 'BTC-USDT-SWAP',
    'side': 'buy',
    'posSide': 'long',
    'tdMode': 'cross',
    'state': 'live',
    'sz': '2',
    'ordIdList': ['910'],
    'actualSz': '2',
    'private': 'sentinel',
}
BY: Row = {
    'strategyId': BYID,
    'symbol': 'BTCUSDT',
    'category': 'UTA_USDT',
    'side': 'Buy',
    'status': 2,
    'strategyType': 'twap',
    'size': '2',
    'executedSize': '0.25',
    'leverageType': 0,
    'private': 'sentinel',
}
BN: Row = {
    'symbol': 'BTCUSDT',
    'algoId': 123,
    'clientAlgoId': CID,
    'positionSide': 'LONG',
    'side': 'BUY',
    'algoType': 'TWAP',
    'algoStatus': 'WORKING',
    'totalQty': '2',
    'executedQty': '0.25',
    'private': 'sentinel',
}
KR: Row = {
    'strategy_id': KRID,
    'status': 'open',
    'details': {
        'asset_class': 'forex',
        'symbol': 'BTC/USD',
        'side': 'buy',
        'strategy_type': 'twap',
        'volume': '2',
        'filled_volume': '0.25',
        'total_fee': '2.55',
        'ordertype': 'limit',
        'price': '90000',
        'starttm': '1781169958',
        'expiretm': '1781173558',
    },
    'private': 'sentinel',
}
KPAIR: Row = {
    'result': {
        'XXBTZUSD': {
            'altname': 'XBTUSD',
            'wsname': 'XBT/USD',
            'aclass_base': 'currency',
            'aclass_quote': 'currency',
            'lot_multiplier': 1,
            'ordermin': '0.00006',
            'costmin': '0.5',
            'tick_size': '0.1',
            'lot_decimals': 8,
            'cost_decimals': 5,
            'status': 'online',
        }
    },
    'error': [],
}


def wire(mp: pytest.MonkeyPatch, venue: str) -> Wire:
    api = Wire(
        mp,
        venue,
        dict(HOSTS, kraken='api.kraken.com')[venue],
        *(['api.binance.com'] if venue == 'binance' else []),
    )
    if venue == 'kraken':
        profiles.save('kraken', lambda: ('fake-key', base64.b64encode(b'local-only').decode()))
    else:
        api.login()
    return api


def ok(data: Row) -> Row:
    return {'code': '0', 'data': [data]}


def kr(data: Row) -> Row:
    return {'error': [], 'result': {'strategies': {KRID: data}}}


def by(data: Row, cursor: str = '') -> Row:
    return {'retCode': 0, 'result': {'list': [data], 'nextCursor': cursor}}


def bn(data: Row) -> Row:
    return {'total': 1, 'orders': [data]}
