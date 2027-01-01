from typing import TYPE_CHECKING

from tests.rest_helpers import Wire


if TYPE_CHECKING:
    import pytest

    from votli.core.values import Row

PREFIX = '--venue uniswap --product swap '
WALLET = '0x' + '1' * 40
TOKEN = '0x' + '2' * 40
OUTPUT = '0x' + '3' * 40
NEXT = '0x' + '4' * 40
URL = 'https://trade-api.gateway.uniswap.org/v1/'
TERMS = f' --swapper {WALLET} --token-in {TOKEN} --token-out {OUTPUT} --chain-id 1 --amount 1201000000000000000 --slippage 0.25 --trade-type exact-input'
INPUT = {'amount': '1201000000000000000', 'token': TOKEN}
OUT = {
    'amount': '2000000000000000000',
    'token': OUTPUT,
    'recipient': WALLET,
    'minimumAmount': '1995000000000000000',
}
POOL = {
    'type': 'v3-pool',
    'tokenIn': {'address': TOKEN, 'chainId': 1},
    'tokenOut': {'address': OUTPUT, 'chainId': 1},
    'fee': '500',
}
DATA: Row = {
    'chainId': 1,
    'swapper': WALLET,
    'input': INPUT,
    'output': OUT,
    'route': [[POOL]],
    'quoteId': 'native-q',
    'tradeType': 'EXACT_INPUT',
    'slippage': 0.25,
}


def connect(monkeypatch: pytest.MonkeyPatch) -> Wire:
    api = Wire(monkeypatch, 'uniswap', 'trade-api.gateway.uniswap.org')
    api.login()
    return api
