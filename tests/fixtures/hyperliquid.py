import json
import time
from typing import TYPE_CHECKING

from eth_account import Account
from hyperliquid.utils.signing import sign_l1_action


if TYPE_CHECKING:
    from unittest.mock import Mock

    from votli.core.values import Row

PERP = '--venue hyperliquid --product usdc_perpetual '
CASH = '--venue hyperliquid --product spot '
BTC = {'name': 'BTC', 'szDecimals': 5}
META = {
    'collateralToken': 0,
    'universe': [
        BTC,
        {'name': 'OLD', 'szDecimals': 1, 'isDelisted': True},
        {'name': 'kTEST', 'szDecimals': 0},
    ],
}
PAIR = {'name': '@107', 'index': 107, 'tokens': [150, 0]}
TOKENS = [
    {'name': 'HYPE', 'index': 150, 'szDecimals': 2},
    {'name': 'USDC', 'index': 0, 'szDecimals': 8},
    {'name': 'PURR', 'index': 1, 'szDecimals': 0},
]
SPOT = {'tokens': TOKENS, 'universe': [PAIR, {'name': 'PURR/USDC', 'index': 0, 'tokens': [1, 0]}]}
LEVEL = {'px': '110.01', 'sz': '0.4', 'n': 1}
BOOK = {
    'coin': '@107',
    'time': 1777777777777,
    'levels': [[LEVEL, LEVEL | {'px': '110'}], [LEVEL | {'px': '110.02'}]],
}
USER = '0x' + '1' * 40
CLIENT = '0x' + '2' * 32
ARG = ' --address ' + USER
ORDER = {
    'coin': '@107',
    'oid': 9384,
    'cloid': CLIENT,
    'side': 'A',
    'timestamp': 1777777777777,
    'sz': '0.0',
    'origSz': '2.0',
    'limitPx': '10.0',
    'reduceOnly': False,
}
STATE = {
    'status': 'order',
    'order': {'order': ORDER, 'status': 'filled', 'statusTimestamp': 1777777777888},
}
FILL = {
    'coin': 'BTC',
    'side': 'B',
    'tid': 20,
    'oid': 38,
    'time': 1777777777777,
    'fee': '-0.001',
    'feeToken': 'USDC',
    'sz': '1',
    'px': '120',
}
BAL = {'coin': 'USDC', 'token': 0, 'total': '8.80', 'hold': '2.5'}
NOW = time.time_ns() // 1_000_000
EXPIRES = NOW + 600000
ROLE = {'role': 'agent', 'data': {'user': USER}}


def signed(wire: Mock, action: Row, *, mainnet: bool = True) -> tuple[str, Row]:
    identity = Account.create()
    signature = sign_l1_action(identity, action, None, NOW, EXPIRES, mainnet)
    wire.credentials.side_effect = [json.dumps(signature)]
    return identity.address.lower(), signature


def response(state: object, action: str = 'order') -> Row:
    return {'status': 'ok', 'response': {'type': action, 'data': {'statuses': [state]}}}
