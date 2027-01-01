import json
import time
from typing import TYPE_CHECKING

from eth_account import Account
from eth_account.messages import encode_typed_data

from tests.rest_helpers import Wire


if TYPE_CHECKING:
    from unittest.mock import Mock

    import pytest

    from votli.core.values import Row

PERP = '--venue aster '
CASH = '--venue aster --product spot '
SYMBOL = 'BTCUSDT'
ASSET = ' --symbol ' + SYMBOL
TIME = 1777777777777


def prefix(cash: bool) -> str:
    return CASH if cash else PERP


def endpoint(cash: bool) -> str:
    return 'https://sapi.asterdex.com/api/v3/' if cash else 'https://fapi.asterdex.com/fapi/v3/'


def product(*, cash: bool = False) -> Row:
    filters: list[Row] = [
        {
            'filterType': 'PRICE_FILTER',
            'minPrice': '0.01',
            'maxPrice': '1000000',
            'tickSize': '0.01' if cash else '0.1',
        },
        {
            'filterType': 'LOT_SIZE',
            'minQty': '0.00001' if cash else '0.001',
            'maxQty': '100',
            'stepSize': '0.00001' if cash else '0.001',
        },
        {'filterType': 'MARKET_LOT_SIZE', 'minQty': '0.001', 'maxQty': '10', 'stepSize': '0.001'},
    ]
    result: Row = {
        'symbol': SYMBOL,
        'baseAsset': 'BTC',
        'quoteAsset': 'USDT',
        'status': 'TRADING',
        'filters': filters,
        'orderTypes': ['LIMIT', 'MARKET'],
        'timeInForce': ['GTC', 'IOC', 'GTX', 'HIDDEN'],
    }
    if cash:
        filters.extend(
            [
                {'filterType': 'MIN_NOTIONAL', 'minNotional': '10'},
                {'filterType': 'NOTIONAL', 'minNotional': '10'},
            ]
        )
    else:
        filters.append({'filterType': 'MIN_NOTIONAL', 'notional': '5'})
        result.update(contractType='PERPETUAL', marginAsset='USDT')
    return result


def catalog(*, cash: bool = False) -> Row:
    return {'symbols': [product(cash=cash)]}


def connect(monkeypatch: pytest.MonkeyPatch, *, cash: bool) -> Wire:
    return Wire(monkeypatch, 'aster', 'sapi.asterdex.com' if cash else 'fapi.asterdex.com')


USER = '0x' + '4' * 40
OID = '100008'
ORDER: Row = {
    'symbol': SYMBOL,
    'orderId': int(OID),
    'clientOrderId': 'test:1',
    'side': 'BUY',
    'executedQty': '0.01',
    'origQty': '1',
    'status': 'PARTIALLY_FILLED',
    'type': 'LIMIT',
}


FILL: Row = {
    'symbol': SYMBOL,
    'id': 197,
    'orderId': int(OID),
    'side': 'BUY',
    'time': TIME,
    'price': '10.01',
    'qty': '1.0',
    'commission': '0.012',
    'commissionAsset': 'USDT',
    'positionSide': 'LONG',
}


def sign(wire: Mock, *, age: int = 0, wrong: bool = False) -> str:
    wallet = Account.create()

    def respond(prompt: str) -> str:
        assert 'asterdex.com/' in prompt
        payload = json.loads(
            prompt.rsplit('\n', maxsplit=1)[-1].split(' External EIP-712 signature', maxsplit=1)[0]
        )
        assert payload['domain'] == {
            'name': 'AsterSignTransaction',
            'version': '1',
            'chainId': 1666,
            'verifyingContract': '0x' + '0' * 40,
        }
        if wrong:
            payload['message']['msg'] += '&extra=1'
        signature = wallet.sign_message(encode_typed_data(full_message=payload))
        return '0x' + signature.signature.hex().removeprefix('0x')

    wire.credentials.side_effect = respond
    return f' --address {USER} --signer {wallet.address} --nonce {time.time_ns() // 1000 - age}'
