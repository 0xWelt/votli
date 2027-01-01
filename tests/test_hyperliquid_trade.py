"""Offline signatures only. No key or account leaves the test process."""

import json
import time
from typing import TYPE_CHECKING

import pytest
from eth_account import Account
from hyperliquid.utils.signing import sign_l1_action

from votli.core import transport

from tests.helpers import run
from tests.rest_helpers import Wire
from tests.test_hyperliquid import CASH, META, PERP, SPOT
from tests.test_hyperliquid_read import CLIENT, ORDER, STATE, USER


if TYPE_CHECKING:
    from unittest.mock import Mock

    from votli.core.values import Row


NOW = time.time_ns() // 1_000_000
EXPIRES = NOW + 600000
COIN = f' --asset-id 10107 --symbol @107 --address {USER} --nonce {NOW} --expires-after {EXPIRES}'
BUY = (
    CASH
    + 'trade place-order'
    + COIN
    + ' --quantity 1.200 --unit base --price 22.010 --side buy --time-in-force alo --client-id '
    + CLIENT
)
SELL = (
    PERP
    + f'trade place-order --address {USER} --symbol BTC --asset-id 0 --side sell --unit base --quantity 0.012 --price 100003 --reduce-only'
)
CANCEL = CASH + 'trade cancel-order' + COIN
INTENT: Row = {
    'type': 'order',
    'orders': [
        {
            'a': 10107,
            'b': True,
            'p': '22.01',
            's': '1.2',
            'r': False,
            't': {'limit': {'tif': 'Alo'}},
            'c': CLIENT,
        }
    ],
    'grouping': 'na',
}
ROLE = {'role': 'agent', 'data': {'user': USER}}
OPEN = STATE | {'order': {'order': ORDER | {'sz': '2.0'}, 'status': 'open', 'statusTimestamp': NOW}}


@pytest.fixture
def api(monkeypatch: pytest.MonkeyPatch) -> Wire:
    return Wire(monkeypatch, 'hyperliquid', 'api.hyperliquid.xyz')


def signed(wire: Mock, action: Row, *, mainnet: bool = True) -> tuple[str, Row]:
    identity = Account.create()
    signature = sign_l1_action(identity, action, None, NOW, EXPIRES, mainnet)
    wire.credentials.side_effect = [json.dumps(signature)]
    return identity.address.lower(), signature


def response(state: object, action: str = 'order') -> Row:
    return {'status': 'ok', 'response': {'type': action, 'data': {'statuses': [state]}}}


def test_preview_and_check(api: Wire, capsys: pytest.CaptureFixture[str], wire: Mock) -> None:
    assert run(BUY, '') == 0
    data = json.loads(capsys.readouterr().out)
    assert data['payload'] == {'action': INTENT, 'nonce': NOW, 'expiresAfter': EXPIRES}
    assert data['status'] == 'preview'
    assert not data['instrumentChecked']
    assert data['lookup'].endswith('--client-id ' + CLIENT)
    assert not api.calls
    api.reply(META)
    assert run(SELL, '--check') == 0
    data = json.loads(capsys.readouterr().out)
    assert data['instrumentChecked']
    assert data['payload']['action']['orders'] == [
        {'a': 0, 'b': False, 'p': '100003', 's': '0.012', 'r': True, 't': {'limit': {'tif': 'Gtc'}}}
    ]
    assert api.body() == {'type': 'meta'}
    wire.credentials.assert_not_called()


@pytest.mark.parametrize(
    ('command', 'mode', 'code'),
    [
        (BUY.replace('10107', '107'), '', 1),
        (BUY.replace('22.010', '12.3456'), '', 1),
        (BUY + ' --reduce-only', '', 3),
        (SELL.replace('100003', '0.01'), '--check', 1),
        (SELL.replace('0.012', '0.000001'), '--check', 1),
        (SELL.replace('--asset-id 0', '--asset-id 1'), '--check', 1),
    ],
)
def test_invalid_order(api: Wire, wire: Mock, command: str, mode: str, code: int) -> None:
    api.reply(META)
    assert run(command, mode) == code
    assert len(api.calls) == int(mode == '--check')
    wire.credentials.assert_not_called()


@pytest.mark.parametrize(
    ('reply', 'result', 'code'),
    [
        (response({'resting': {'oid': 56}}), 'accepted', 0),
        (response({'filled': {'oid': 56, 'totalSz': '1.2', 'avgPx': '22'}}), 'accepted', 0),
        (response({'filled': {'oid': 56, 'totalSz': '1', 'avgPx': '22'}}), 'partial', 5),
        (response({'error': 'rejected by exchange'}), 'rejected', 4),
        ({'status': 'err', 'response': 'generic reject'}, 'rejected', 4),
        (response({'resting': {'oid': 56, 'cloid': 'wrong'}}), 'unknown', 6),
        (response({'filled': {'oid': 56, 'totalSz': '2', 'avgPx': '22'}}), 'unknown', 6),
        (response({'error': 'ambiguous', 'resting': {'oid': 5}}), 'unknown', 6),
        (response({}, 'cancel'), 'unknown', 6),
        (response({'resting': {'oid': False}}), 'unknown', 6),
        (transport.Response(503, b'{}'), 'unknown', 6),
        (TimeoutError(), 'unknown', 6),
    ],
)
def test_submit_once(
    api: Wire, wire: Mock, capsys: pytest.CaptureFixture[str], reply: object, result: str, code: int
) -> None:
    address, signature = signed(wire, INTENT)
    api.reply(SPOT, ROLE, reply)
    assert run(BUY) == code
    output = capsys.readouterr()
    assert str(signature['r']) not in output.out + output.err
    data = json.loads(output.out)
    assert data['status'] == result
    assert data['events'][0]['status'] == 'preview'
    assert len(api.calls) == 3
    assert api.body(1) == {'type': 'userRole', 'user': address}
    assert api.calls[2][1] == 'https://api.hyperliquid.xyz/exchange'
    assert api.body() == {
        'action': INTENT,
        'nonce': NOW,
        'signature': signature,
        'expiresAfter': EXPIRES,
    }
    assert data['lookup'].endswith('--client-id ' + CLIENT)


@pytest.mark.parametrize(
    ('flag', 'action'),
    [
        (' --order-id 9384', {'type': 'cancel', 'cancels': [{'a': 10107, 'o': 9384}]}),
        (
            ' --client-id ' + CLIENT,
            {'type': 'cancelByCloid', 'cancels': [{'asset': 10107, 'cloid': CLIENT}]},
        ),
    ],
)
def test_cancel_exact_order(api: Wire, wire: Mock, flag: str, action: Row) -> None:
    signed(wire, action)
    api.reply(SPOT, OPEN, ROLE, response('success', 'cancel'))
    assert run(CANCEL + flag) == 0
    assert api.body(1)['type'] == 'orderStatus'
    assert api.body()['action'] == action


def test_cancel_unknown(api: Wire, wire: Mock) -> None:
    api.reply(SPOT, {'status': 'unknownOid'})
    assert run(CANCEL + ' --order-id 9384') == 1
    wire.credentials.assert_not_called()
    assert len(api.calls) == 2


@pytest.mark.parametrize(
    'signature',
    ['malformed', '{"v":28,"s":"0x0","r":"0x0"}', '{"v":27,"s":"0x1","r":"0x1","v":28}'],
)
def test_invalid_signature(
    api: Wire, wire: Mock, capsys: pytest.CaptureFixture[str], signature: str
) -> None:
    wire.credentials.side_effect = [signature]
    api.reply(SPOT)
    assert run(BUY) == 1
    streams = capsys.readouterr()
    assert signature not in streams.out + streams.err
    assert json.loads(streams.out)['status'] == 'not_sent'
    assert len(api.calls) == 1


@pytest.mark.parametrize('failure', ['user', 'agent', 'network', 'content'])
def test_unverified_signer(api: Wire, wire: Mock, failure: str) -> None:
    address, _ = signed(wire, INTENT, mainnet=failure != 'network')
    wrong = '0x' + '4' * 40
    api.reply(
        SPOT, {'role': 'agent', 'data': {'user': wrong}} if failure == 'agent' else {'role': 'user'}
    )
    command = BUY
    if failure in ('content', 'network'):
        command = BUY.replace(USER, address)
    if failure == 'content':
        command = command.replace('22.010', '22.02')
    assert run(command) == 1
    assert len(api.calls) == 2


def test_native_account(api: Wire, wire: Mock) -> None:
    address, _ = signed(wire, INTENT)
    api.reply(SPOT, {'role': 'user'}, response({'resting': {'oid': 56}}))
    assert run(BUY.replace(USER, address)) == 0
    assert len(api.calls) == 3


def test_spot_help_and_native_only(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exc:
        run(CASH + 'trade place-order --help', '')
    assert exc.value.code == 0
    help_text = capsys.readouterr().out
    assert '--reduce-only' not in help_text
    assert 'signature' in help_text
    assert run(BUY.replace('--price 22.010', '--order-type market')) == 3
    assert json.loads(capsys.readouterr().out)['status'] == 'not_sent'
    assert not api.calls


def test_stale_signature(api: Wire, wire: Mock) -> None:
    identity = Account.create()
    expiry = NOW - 1
    signature = sign_l1_action(identity, INTENT, None, NOW, expiry, True)
    wire.credentials.side_effect = [json.dumps(signature)]
    api.reply(SPOT, ROLE)
    assert run(BUY.replace(str(EXPIRES), str(expiry))) == 1
    assert all(not call[1].endswith('/exchange') for call in api.calls)


def test_limit_violation_in_receipt(api: Wire, wire: Mock) -> None:
    signed(wire, INTENT)
    api.reply(SPOT, ROLE, response({'filled': {'oid': 32, 'totalSz': '1.2', 'avgPx': '23'}}))
    assert run(BUY) == 6
    assert len(api.calls) == 3
