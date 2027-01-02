"""Scope CLOB credentials to the trading host. Feed synthetic balances and orders."""

import base64
import hmac
import json
import sys
from typing import TYPE_CHECKING

import pytest

from votli.core import transport

from tests.fixtures.polymarket import (
    ASSET,
    CONDITION,
    KEY,
    LEGACY,
    LIVE,
    MARKET,
    OID,
    OTHER,
    OUTCOME,
    PREFIX,
    RECORD,
    SCOPE,
    SECRET,
    SIGNER,
    USER,
    connect,
    login,
)
from tests.helpers import run


if TYPE_CHECKING:
    from pathlib import Path

    from votli.core.values import Row

    from tests.rest_helpers import Wire


BALANCE = PREFIX + 'account get-balance' + USER + ' --signature-type 0'
PERM = PREFIX + 'account get-permissions' + USER
ORDER = PREFIX + 'trade get-order' + SCOPE + ' --order-id ' + OID
OPEN = PREFIX + 'trade get-open-orders' + SCOPE
FILLS = PREFIX + 'trade get-fills' + SCOPE
POSITION = PREFIX + 'account get-positions' + KEY + ' --address ' + SIGNER
FUNDS = {'balance': '12000000', 'allowances': {OTHER: '10000000'}}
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
    assert not api.calls
    login(api)
    monkeypatch.setattr(sys.stdin, 'isatty', lambda: False)
    api.reply(RECORD, LIVE | {'status': 'MATCHED'})
    assert run(ORDER, '') == 0
    assert api.calls[-1][2]['POLY_SIGNATURE']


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


HISTORY = PREFIX + 'trade get-fill-history' + SCOPE
WINDOW = ' --start-time 1700000000000 --end-time 1700000002000'
FIRST = MAKER | {'match_time': '1700000001', 'match_time_micro': '1700000001999999'}
SECOND = TAKER | {'id': 'fill-2', 'match_time': '1700000000', 'status': 'TRADE_STATUS_FAILED'}


def test_match_history(api: Wire, capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    login(api)
    api.reply(
        RECORD,
        page(TAKER | {'id': 'late', 'match_time': '1700000002'}, FIRST) | {'next_cursor': 'MTAw'},
        page(SECOND, TAKER | {'id': 'old', 'match_time': '1699999999'}),
    )
    assert run(HISTORY + WINDOW + ' --export-dir ' + str(tmp_path), '') == 0
    table = json.loads(capsys.readouterr().out)
    assert 'data' not in table
    assert table['count'] == 2
    assert table['confirmedCount'] == 1
    assert not table['possiblyTruncated']
    assert table['startMs'] == 1700000000000
    assert table['endMs'] == 1700000002000
    assert len(api.calls) == 3
    args = {
        'after': ['1699999999'],
        'before': ['1700000002'],
        'maker_address': [SIGNER],
        'market': [CONDITION],
    }
    assert api.params(1) == args
    assert api.params(2) == args | {'next_cursor': ['MTAw']}
    assert 'POLY_SIGNATURE' not in api.calls[0][2]
    for method, url, h, _ in api.calls[1:]:
        assert method == 'GET'
        assert url.startswith('https://clob.polymarket.com/data/trades?')
        assert h['POLY_ADDRESS'] == SIGNER
    (file,) = tmp_path.glob('vt-*.json')
    raw = file.read_text()
    assert str(file) == table['file']
    assert OTHER not in raw
    assert 'private' not in raw
    assert SECRET not in raw
    results = json.loads(raw)['data']
    assert [v['tradeId'] for v in results] == ['fill-1', 'fill-2']
    assert [v['role'] for v in results] == ['MAKER', 'TAKER']
    assert results[1]['state'] == 'TRADE_STATUS_FAILED'
    assert len(results[0]['legs']) == 1
    assert results[0]['legs'][0]['orderId'] == OID


def test_partial_second_matches(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    login(api)
    api.reply(RECORD, page(FIRST, FIRST | {'id': 'ms', 'match_time_micro': '1700000001010000'}))
    assert run(HISTORY + ' --start-time 1700000001010 --end-time 1700000001999', '') == 0
    assert [v['tradeId'] for v in json.loads(capsys.readouterr().out)['data']] == ['ms']


@pytest.mark.parametrize(
    'patch',
    [
        {'match_time': None},
        {'match_time': '1666666666'},
        {'match_time_micro': '1700000002000000'},
        {'match_time_micro': 'bad'},
        {'market': OID},
        {'id': ''},
        {'trader_side': 'OTHER'},
        {'maker_orders': [LEG | {'maker_address': OTHER}]},
        {'maker_orders': [LEG | {'order_id': 'missing'}]},
        {'maker_orders': [LEG, LEG]},
    ],
)
def test_unverified_history(api: Wire, patch: Row) -> None:
    login(api)
    api.reply(RECORD, page(FIRST | patch))
    assert run(HISTORY + WINDOW, '') == 1


@pytest.mark.parametrize(
    'last',
    [
        page(FIRST),
        page(SECOND) | {'next_cursor': 'opaque'},
        page() | {'next_cursor': 'different'},
    ],
)
def test_stalled_history(api: Wire, last: Row, tmp_path: Path) -> None:
    login(api)
    api.reply(RECORD, page(FIRST) | {'next_cursor': 'opaque'}, last)
    assert run(HISTORY + WINDOW + ' --export-dir ' + str(tmp_path), '') == 1
    assert not list(tmp_path.glob('vt-*.json'))


def test_ambiguous_history_time(api: Wire) -> None:
    login(api)
    api.reply(RECORD, page(SECOND))
    assert run(HISTORY + ' --start-time 1700000000001 --end-time 1700000002000', '') == 1


def test_unpaired_start(api: Wire) -> None:
    assert run(HISTORY + ' --start-time 1700000000001', '') != 0
    assert not api.calls
