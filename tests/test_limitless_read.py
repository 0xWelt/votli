"""Signed reads on one synthetic Limitless profile."""

import json
import sys
from typing import TYPE_CHECKING

import pytest

from votli.core import transport

from tests.fixtures.limitless import (
    AMM,
    DATA,
    KEY,
    NO,
    OID,
    ORDER,
    PREFIX,
    PROFILE,
    SYMBOL,
    TOKENS,
    YES,
    connect,
    found,
    login,
    verify,
)
from tests.helpers import run


if TYPE_CHECKING:
    from votli.core.values import Row

    from tests.rest_helpers import Wire

OPEN_ORDER = ORDER | {
    'type': 'GTC',
    'token': YES,
    'side': 'BUY',
    'originalSize': '10000000',
    'remainingSize': '5000000',
    'status': 'LIVE',
}
HOLD = {
    'market': {'slug': SYMBOL},
    'tokensBalance': {'yes': '5000000', 'no': '0'},
    'positions': {'yes': {'cost': '2500000', 'info': 'private'}},
}
TRADE = {
    'market': {'slug': SYMBOL},
    'strategy': 'Limit Buy',
    'outcomeIndex': 0,
    'blockTimestamp': 1798778078,
    'orderId': OID,
    'collateralAmount': '1000000',
    'outcomeTokenAmount': '2000000',
    'extra': 'private',
}
PERM = PREFIX + 'account get-permissions'
POS = PREFIX + 'account get-positions' + KEY
LOOKUP = PREFIX + 'trade get-order' + KEY
OPEN = PREFIX + 'trade get-open-orders' + KEY
FILLS = PREFIX + 'trade get-fills' + KEY


@pytest.fixture
def api(monkeypatch: pytest.MonkeyPatch) -> Wire:
    api = connect(monkeypatch)
    login(api)
    return api


def test_profile(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    api.reply(PROFILE, TOKENS, PROFILE, transport.Response(403, b'{}'), PROFILE, [])
    assert run(PERM, '') == 0
    out = capsys.readouterr().out
    assert 'private' not in out
    assert 'sample' not in out
    assert json.loads(out)['scopes'] == ['trading']
    verify(api)
    assert run(PERM, '') == 0
    result = json.loads(capsys.readouterr().out)
    assert not result['scopeChecked']
    assert result['scopes'] is None
    assert run(PERM, '') != 0


def test_scope(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    api.reply(DATA, PROFILE, [OPEN_ORDER], DATA, PROFILE, found(ORDER))
    assert run(OPEN + ' --limit 1', '') == 0
    assert api.params() == {'limit': ['1'], 'statuses': ['LIVE']}
    verify(api)
    assert 'lmts-api-key' not in api.calls[0][2]
    data = json.loads(capsys.readouterr().out)
    assert data['possiblyTruncated']
    assert data['data'][0]['orderId'] == OID
    assert run(LOOKUP + ' --client-id c1', '') == 0
    verify(api)
    assert api.body() == {'items': [{'clientOrderId': 'c1'}]}
    out = capsys.readouterr().out
    assert 'private' not in out
    assert 'signature' not in out
    result = json.loads(out)
    assert result['orderId'] == OID
    assert result['settlementStatus'] == 'RETRYING'


def test_missing(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    api.reply(DATA, PROFILE, {'results': [{'index': 0, 'status': 'not_found'}]})
    assert run(LOOKUP + ' --order-id ' + OID, '') == 6
    assert json.loads(capsys.readouterr().out)['status'] == 'unknown'
    assert len(api.calls) == 3


def test_inventory(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    api.reply(
        DATA,
        {'clob': [HOLD, HOLD | {'market': {'slug': 'other'}}]},
        AMM,
        {'amm': [{'market': {'slug': SYMBOL}, 'outcomeIndex': 1, 'outcomeTokenAmount': '100'}]},
        DATA,
        {'clob': [{'market': {'slug': SYMBOL}, 'outcomeIndex': 1, 'size': '2.5'}]},
    )
    assert run(POS, '') == 0
    out = capsys.readouterr().out
    assert 'private' not in out
    result = json.loads(out)['data']
    assert len(result) == 2
    assert result[0]['amount'] == '5000000'
    assert run(POS, '') == 0
    assert json.loads(capsys.readouterr().out)['data'] == [
        {'outcome': 'no', 'amount': '100', 'unit': 'raw'}
    ]
    assert run(POS, '') == 0
    assert json.loads(capsys.readouterr().out)['data'][0]['outcome'] == NO


def test_history(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    api.reply(DATA, {'data': [TRADE, TRADE | {'strategy': 'Split'}], 'nextCursor': 'end='})
    assert run(FILLS + ' --cursor ab+', '') == 0
    verify(api)
    assert api.params()['market'] == [SYMBOL]
    assert api.params()['cursor'] == ['ab+']
    out = capsys.readouterr().out
    result = json.loads(out)
    assert 'private' not in out
    assert result['nextCursor'] == 'end='
    assert len(result['data']) == 1
    assert result['data'][0]['outcome'] == YES


@pytest.mark.parametrize(
    'change',
    [
        {'ownerId': 78},
        {'marketId': '290'},
        {'market': {'slug': 'next'}},
        {'tokenId': '10'},
        {'side': True},
        {'id': 'ca276121-0d68-456d-b73c-364270155115'},
    ],
)
def test_wrong_record(api: Wire, change: Row) -> None:
    api.reply(DATA, PROFILE, found(ORDER | change))
    assert run(LOOKUP + ' --order-id ' + OID, '') != 0


def test_refuse(monkeypatch: pytest.MonkeyPatch) -> None:
    api = connect(monkeypatch)
    assert run(PERM, '') != 0
    login(api)
    monkeypatch.setattr(sys.stdin, 'isatty', lambda: False)
    assert run(OPEN, '') != 0
    assert not api.calls
