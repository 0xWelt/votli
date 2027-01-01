"""Scope CLOB credentials to the trading host. Feed synthetic balances and orders."""

import base64
import hmac
import json
import sys
from typing import TYPE_CHECKING

import pytest

from votli.auth import profiles
from votli.core import transport

from tests.helpers import run
from tests.test_polymarket import (
    ASSET,
    CONDITION,
    KEY,
    LEGACY,
    MARKET,
    OUTCOME,
    PREFIX,
    RECORD,
    connect,
)


if TYPE_CHECKING:
    from votli.core.values import Row

    from tests.rest_helpers import Wire


SIGNER = '0x' + '10' * 20
OTHER = '0x' + 'ab' * 20
OID = '0x' + 'cd' * 32
USER = ' --signer ' + SIGNER
SCOPE = USER + ' --maker ' + SIGNER + KEY
BALANCE = PREFIX + 'account get-balance' + USER + ' --signature-type 0'
PERM = PREFIX + 'account get-permissions' + USER
ORDER = PREFIX + 'trade get-order' + SCOPE + ' --order-id ' + OID
OPEN = PREFIX + 'trade get-open-orders' + SCOPE
FILLS = PREFIX + 'trade get-fills' + SCOPE
POSITION = PREFIX + 'account get-positions' + KEY + ' --address ' + SIGNER
SECRET = 'ZmFrZS1zZWNyZXQ='
FUNDS = {'balance': '12000000', 'allowances': {OTHER: '10000000'}}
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
TAKER = LIVE | {
    'id': 'fill-1',
    'trader_side': 'TAKER',
    'status': 'TRADE_STATUS_CONFIRMED',
    'taker_order_id': OID,
    'size': '3.5',
}
LEG = LIVE | {'order_id': OID, 'matched_amount': '3.5'}
MAKER = TAKER | {
    'trader_side': 'MAKER',
    'maker_address': OTHER,
    'maker_orders': [LEG, LEG | {'maker_address': OTHER}],
}
PAGING = {'pagination': {'has_more': False}}
ENTRY = {
    'token_id': ASSET,
    'proxy_wallet': SIGNER,
    'condition_id': CONDITION,
    'outcome': 'Up',
    'current_size': 2.5,
    'profile_image': 'private',
    'name': 'private',
}


def page(*items: Row) -> Row:
    return {'data': list(items), 'count': len(items), 'next_cursor': 'LTE='}


def login(api: Wire) -> None:
    profiles.save(api.venue, lambda: ('fake-key', SECRET, 'fake-pass'))


@pytest.fixture
def api(monkeypatch: pytest.MonkeyPatch) -> Wire:
    return connect(monkeypatch)


def test_public(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    api.reply(
        RECORD,
        PAGING | {'data': [ENTRY]},
        RECORD,
        {
            'pagination': {'has_more': True, 'next_cursor': 'more'},
            'data': [ENTRY | {'size': 2, 'price': 0.2122, 'side': 'SELL'}],
        },
    )
    assert run(POSITION + ' --state redeemable-lost', '') == 0
    result = capsys.readouterr().out
    assert 'private' not in result
    assert json.loads(result)['data'][0]['current_size'] == '2.5'
    assert api.params()['user'] == [SIGNER]
    assert api.params()['status'] == ['REDEEMABLE_LOST']
    assert run(MARKET + 'get-recent-trades' + KEY + ' --cursor opaque', '') == 0
    assert api.params() == {'condition': [CONDITION], 'cursor': ['opaque'], 'taker_only': ['true']}
    result = capsys.readouterr().out
    assert 'private' not in result
    assert SIGNER not in result
    assert json.loads(result)['nextCursor'] == 'more'
    assert all('POLY_SIGNATURE' not in c[2] for c in api.calls)


@pytest.mark.parametrize(
    'bad',
    [{'proxy_wallet': OTHER}, {'outcome': 'Down'}, {'condition_id': OID}, {'token_id': LEGACY}],
)
def test_public_mismatch(api: Wire, bad: Row) -> None:
    api.reply(RECORD, PAGING | {'data': [ENTRY | bad]})
    assert run(POSITION, '') != 0


def test_no_credential(api: Wire, monkeypatch: pytest.MonkeyPatch) -> None:
    assert run(ORDER, '') != 0
    login(api)
    monkeypatch.setattr(sys.stdin, 'isatty', lambda: False)
    assert run(ORDER, '') != 0
    assert not api.calls


def test_l2(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    login(api)
    api.reply(
        {'closed_only': True, 'extra': 'private'},
        FUNDS,
        RECORD,
        FUNDS,
        RECORD | {'version': 'v1'},
        FUNDS,
    )
    assert run(PERM, '') == 0
    assert json.loads(capsys.readouterr().out)['closedOnly']
    assert run(BALANCE, '') == 0
    assert api.params() == {'asset_type': ['COLLATERAL'], 'signature_type': ['0']}
    for token, kind in [(ASSET, 'CONDITIONAL-V2'), (LEGACY, 'CONDITIONAL')]:
        assert run(BALANCE + KEY + ' --outcome ' + token, '') == 0
        assert api.params()['asset_type'] == [kind]
        assert api.params()['token_id'] == [token]
        assert 'POLY_ADDRESS' not in api.calls[-2][2]
        headers = api.calls[-1][2]
        signed = (headers['POLY_TIMESTAMP'] + 'GET/balance-allowance').encode()
        assert (
            headers['POLY_SIGNATURE']
            == base64.urlsafe_b64encode(hmac.digest(b'fake-secret', signed, 'sha256')).decode()
        )
        assert headers['POLY_ADDRESS'] == SIGNER
        assert headers['POLY_API_KEY'] == 'fake-key'
    out = capsys.readouterr().out
    assert 'fake-' not in out
    assert SECRET not in out
    assert run(BALANCE + OUTCOME, '') != 0


def test_lookup(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    login(api)
    api.reply(
        RECORD,
        LIVE | {'status': 'MATCHED'},
        RECORD,
        page(LIVE) | {'next_cursor': 'after'},
        RECORD,
        transport.Response(404, b'{}'),
    )
    assert run(ORDER, '') == 0
    data = json.loads(capsys.readouterr().out)
    assert data['unmatchedSize'] == '6.5'
    assert data['state'] == 'MATCHED'
    assert 'owner' not in data
    assert data['orderId'] == OID
    assert run(OPEN + OUTCOME + ' --cursor before', '') == 0
    assert api.params() == {'market': [CONDITION], 'asset_id': [ASSET], 'next_cursor': ['before']}
    assert json.loads(capsys.readouterr().out)['nextCursor'] == 'after'
    assert run(ORDER, '') == 6
    assert json.loads(capsys.readouterr().out)['status'] == 'unknown'


@pytest.mark.parametrize('item', [MAKER, TAKER])
def test_trade_role(api: Wire, item: Row, capsys: pytest.CaptureFixture[str]) -> None:
    login(api)
    api.reply(RECORD, page(item))
    assert run(FILLS, '') == 0
    assert api.params()['maker_address'] == [SIGNER]
    out = capsys.readouterr().out
    assert OTHER not in out
    assert 'private' not in out
    result = json.loads(out)
    assert result['nextCursor'] is None
    legs = result['data'][0]['legs']
    assert len(legs) == 1
    assert legs[0]['orderId'] == OID
    assert legs[0]['size'] == '3.5'


@pytest.mark.parametrize(
    ('cmd', 'reply'),
    [
        (ORDER, LIVE | {'maker_address': OTHER}),
        (ORDER, LIVE | {'id': CONDITION}),
        (ORDER, LIVE | {'market': OID}),
        (OPEN, page(LIVE, LIVE)),
        (OPEN, page(LIVE | {'size_matched': '11'})),
        (OPEN + OUTCOME, page(LIVE | {'asset_id': '42'})),
        (OPEN, page(LIVE) | {'count': 0}),
        (FILLS, page(MAKER | {'maker_orders': []})),
        (FILLS, page(TAKER | {'maker_address': OTHER})),
    ],
)
def test_scope(api: Wire, cmd: str, reply: Row) -> None:
    login(api)
    api.reply(RECORD, reply)
    assert run(cmd, '') != 0
    assert len(api.calls) == 2
