"""Synthetic V3 typed signatures. All private responses stop at the request interceptor."""

import json
import time
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

import pytest
from eth_account import Account
from eth_account.messages import encode_typed_data

from tests.helpers import run
from tests.test_aster import ASSET, CASH, PERP, SYMBOL, TIME, catalog, connect, endpoint, prefix


if TYPE_CHECKING:
    from unittest.mock import Mock

    from votli.core.values import Row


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
POS = {
    'symbol': SYMBOL,
    'positionSide': 'SHORT',
    'positionAmt': '-1.2',
    'marginType': 'cross',
    'leverage': '8',
}
FILL = {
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


@pytest.mark.parametrize('cash', [True, False])
def test_private_order(
    wire: Mock, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], *, cash: bool
) -> None:
    api = connect(monkeypatch, cash=cash)
    api.reply(catalog(cash=cash), ORDER if cash else ORDER | {'positionSide': 'LONG'})
    selector = sign(wire)
    assert (
        run(
            prefix(cash)
            + 'trade get-order'
            + ASSET
            + selector
            + ' --client-id test:1 --nonce-window 60000',
            '',
        )
        == 0
    )
    streams = capsys.readouterr()
    assert json.loads(streams.out)['data'][0]['nativeStatus'] == 'PARTIALLY_FILLED'
    assert len(api.calls) == 2
    method, url, headers, body = api.calls[-1]
    assert method == 'GET'
    assert body == b''
    assert url.startswith(endpoint(cash) + 'order?')
    query, signature = urlsplit(url).query.split('&signature=')
    assert signature not in streams.out + streams.err
    assert signature.startswith('0x')
    assert len(signature) == 132
    assert (
        query
        == f'nonce={selector.split()[-1]}&nonceWindow=60000&origClientOrderId=test%3A1&signer={selector.split()[3]}&symbol={SYMBOL}&user={USER}'
    )
    assert set(headers) == {'Accept'}


@pytest.mark.parametrize('case', ['tampered', 'stale', 'future', 'deadline', 'invalid'])
def test_fail_closed(wire: Mock, monkeypatch: pytest.MonkeyPatch, case: str) -> None:
    api = connect(monkeypatch, cash=True)
    options = sign(
        wire,
        age={'stale': 61000000, 'future': -60000000, 'deadline': 3000000}.get(case, 0),
        wrong=case == 'tampered',
    )
    if case == 'invalid':
        wire.credentials.side_effect = ['0x' + '0' * 130]
    assert run(CASH + 'account get-balance' + options + ' --nonce-window 1000', '') == 1
    assert not api.calls


def test_private_balance_and_mode(
    wire: Mock, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    api = connect(monkeypatch, cash=False)
    api.reply(
        [
            {
                'asset': 'USDT',
                'balance': '100',
                'availableBalance': '90',
                'accountAlias': 'private',
            },
            {'asset': 'BTC'},
        ],
        {'dualSidePosition': True},
        catalog(),
        [POS],
        catalog(),
        [FILL],
    )
    for cmd, route in [
        ('account get-balance', 'balance'),
        ('account get-position-mode', 'positionSide/dual'),
        ('account get-positions' + ASSET, 'positionRisk'),
        ('trade get-fills' + ASSET, 'userTrades'),
    ]:
        assert run(PERP + cmd + sign(wire), '') == 0
        streams = capsys.readouterr()
        assert 'private' not in streams.out
        assert api.calls[-1][1].startswith(endpoint(False) + route + '?')
    assert wire.credentials.call_count == 4


def test_spot_balance(
    wire: Mock, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    api = connect(monkeypatch, cash=True)
    api.reply(
        {'balances': [{'asset': 'BTC', 'free': '2', 'locked': '1'}]},
        {'code': -5050, 'msg': 'untrusted'},
    )
    assert run(CASH + 'account get-balance' + sign(wire), '') == 0
    assert api.calls[0][1].startswith(endpoint(True) + 'account?')
    assert run(CASH + 'account get-balance' + sign(wire), '') == 1
    assert 'untrusted' not in capsys.readouterr().out
    assert run(CASH + 'account get-positions' + ASSET + sign(wire), '') == 3
    assert len(api.calls) == 2


@pytest.mark.parametrize(
    ('query', 'reply'),
    [
        ('account get-positions', [POS, POS]),
        ('trade get-fills', [FILL, FILL]),
        ('trade get-order --order-id 2', ORDER | {'positionSide': 'BOTH'}),
        ('trade get-order --client-id bad', ORDER | {'positionSide': 'BOTH'}),
        ('trade get-open-orders', [ORDER | {'positionSide': 'LONG', 'symbol': 'ETHUSDT'}]),
        ('trade get-open-orders', [ORDER | {'positionSide': 'LONG'}] * 2),
    ],
)
def test_mismatch(wire: Mock, monkeypatch: pytest.MonkeyPatch, query: str, reply: object) -> None:
    api = connect(monkeypatch, cash=False)
    api.reply(catalog(), reply)
    assert run(PERP + query + ASSET + sign(wire), '') == 1
    assert len(api.calls) == 2
