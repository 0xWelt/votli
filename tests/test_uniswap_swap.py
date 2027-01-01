"""Check approval reports and unsigned envelopes without granting or sending them."""

import json
import time
from typing import TYPE_CHECKING

import pytest
from eth_abi import encode

from tests.fixtures.uniswap import DATA, NEXT, OUTPUT, PREFIX, TERMS, TOKEN, URL, WALLET, connect
from tests.helpers import run


if TYPE_CHECKING:
    from votli.core.values import Row

    from tests.rest_helpers import Wire


EXPIRY = int(time.time()) + 1800
BUILD = (
    PREFIX
    + 'trade create-swap'
    + TERMS
    + f' --router {NEXT} --deadline {EXPIRY} --quote-id native-q --quote-json '
    + json.dumps(DATA, separators=(',', ':'))
)
CHECK = (
    PREFIX + f'account check-approval --chain-id 1 --wallet {WALLET} --token {TOKEN} --amount 123'
)
HASH = '0x' + '2a' * 32
STATUS = PREFIX + 'trade get-swap --chain-id 1 --tx-hash ' + HASH


def approval(size: int, spender: str = NEXT) -> Row:
    calldata = '0x095ea7b3' + encode(('address', 'uint256'), (spender, size)).hex()
    return {'chainId': 1, 'to': TOKEN, 'from': WALLET, 'value': '0x0', 'data': calldata}


def tx(deadline: int = EXPIRY) -> Row:
    calldata = (
        '0x3593564c' + encode(('bytes', 'bytes[]', 'uint256'), (b'\x00', [b'test'], deadline)).hex()
    )
    return {'chainId': 1, 'from': WALLET, 'to': NEXT, 'value': '0', 'data': calldata}


@pytest.fixture
def api(monkeypatch: pytest.MonkeyPatch) -> Wire:
    return connect(monkeypatch)


def test_approval_report(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    api.reply(
        {'requestId': 'x', 'approval': approval(2**256 - 1), 'cancel': approval(0)},
        {'requestId': 'y', 'approval': None, 'cancel': None},
    )
    assert run(CHECK, '') == 0
    result = json.loads(capsys.readouterr().out)
    assert result['approvalRequired']
    assert result['resetRequired']
    assert result['approval']['unlimited']
    assert result['approval']['spender'] == NEXT
    assert not result['submitted']
    assert 'data' not in result['approval']
    assert run(CHECK, '') == 0
    assert not json.loads(capsys.readouterr().out)['approvalRequired']
    assert [v[1] for v in api.calls] == [URL + 'check_approval'] * 2


@pytest.mark.parametrize(
    'invalid',
    [
        {},
        {'approval': approval(1)},
        {'approval': approval(200) | {'value': '1'}},
        {'approval': approval(123) | {'to': NEXT}},
        {'approval': approval(123) | {'data': '0x12345678'}},
        {'approval': approval(123), 'cancel': approval(0, OUTPUT)},
    ],
)
def test_unexpected_approval(api: Wire, invalid: Row) -> None:
    api.reply({'requestId': 'x'} | invalid)
    assert run(CHECK, '') == 1
    assert len(api.calls) == 1


def test_unsigned(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    api.reply({'requestId': 'x', 'swap': tx()})
    assert run(BUILD, '') == 0
    result = json.loads(capsys.readouterr().out)
    assert result['status'] == 'unsigned'
    assert not result['calldataVerified']
    assert not result['submitted']
    assert result['transaction'] == tx()
    assert len(api.calls) == 1
    method, url, headers, _ = api.calls[0]
    assert method == 'POST'
    assert url == URL + 'swap'
    assert headers['x-permit2-disabled'] == 'true'
    assert headers['x-universal-router-version'] == '2.1.2'
    assert api.body() == {
        'quote': DATA,
        'simulateTransaction': True,
        'deadline': EXPIRY,
        'safetyMode': 'SAFE',
    }


@pytest.mark.parametrize(
    ('invalid', 'code'),
    [
        ({'value': '1'}, 1),
        ({'chainId': 2}, 1),
        ({'from': OUTPUT}, 1),
        ({'to': TOKEN}, 1),
        ({'data': '0x095ea7b3'}, 3),
        ({'data': '0x3593564c'}, 1),
        (tx(EXPIRY + 1), 1),
    ],
)
def test_wrong_calldata(api: Wire, invalid: Row, code: int) -> None:
    api.reply({'requestId': 'x', 'swap': tx() | invalid})
    assert run(BUILD, '') == code
    assert len(api.calls) == 1


def test_quote_mismatch_prevents_request(api: Wire) -> None:
    assert run(BUILD.replace('--quote-id native-q', '--quote-id stale'), '') == 1
    assert run(BUILD.replace(str(EXPIRY), '1'), '') == 1
    assert run(BUILD.replace('--slippage 0.25', '--slippage 0.5'), '') == 1
    assert run(BUILD.replace('"quoteId":', '"quoteId":"x","quoteId":'), '') == 1
    assert not api.calls


@pytest.mark.parametrize('state', ['PENDING', 'SUCCESS', 'NOT_FOUND', 'FAILED', 'EXPIRED'])
def test_status(api: Wire, capsys: pytest.CaptureFixture[str], state: str) -> None:
    api.reply(
        {'requestId': 'x', 'swaps': [{'txHash': HASH, 'status': state, 'swapType': 'CLASSIC'}]}
    )
    assert run(STATUS, '') == (6 if state == 'NOT_FOUND' else 0)
    assert json.loads(capsys.readouterr().out)['nativeStatus'] == state
    assert api.calls[0][0] == 'GET'
    assert api.params() == {'chainId': ['1'], 'txHashes': [HASH]}


def test_wrong_hash(api: Wire) -> None:
    api.reply({'requestId': 'x', 'swaps': [{'txHash': '0x' + '1' * 64, 'status': 'SUCCESS'}]})
    assert run(STATUS, '') == 1


def test_native_approval_is_unavailable(api: Wire) -> None:
    zero = '0x' + '0' * 40
    assert run(CHECK.replace(TOKEN, zero), '') == 3
    assert run(CHECK.replace(WALLET, zero), '') == 1
    assert not api.calls
