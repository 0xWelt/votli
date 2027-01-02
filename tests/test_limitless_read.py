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
    from pathlib import Path

    from votli.core.values import Row

    from tests.rest_helpers import Wire

OPEN_ORDER = ORDER | {
    'type': 'GTC',
    'price': '0.5',
    'createdAt': '2026-12-29T11:00:00Z',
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


def test_unattended_profile(monkeypatch: pytest.MonkeyPatch) -> None:
    api = connect(monkeypatch)
    assert run(PERM, '') != 0
    assert not api.calls
    login(api)
    monkeypatch.setattr(sys.stdin, 'isatty', lambda: False)
    api.reply(DATA, PROFILE, [OPEN_ORDER])
    assert run(OPEN, '') == 0
    verify(api)


ARCHIVE = PREFIX + 'trade get-order-history' + KEY
CANCELED = OPEN_ORDER | {
    'status': 'CANCELED',
    'createdAt': '2026-12-28T23:45:00Z',
    'id': 'ff' + OID[2:],
    'type': 'FAK',
    'clientOrderId': 'batch-2',
    'token': NO,
    'side': 'SELL',
    'remainingSize': '125000.5',
}


def test_user_order_archive(api: Wire, capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    api.reply(DATA, PROFILE, [OPEN_ORDER, CANCELED])
    assert run(ARCHIVE + ' --limit 2 --export-dir ' + str(tmp_path), '') == 0
    verify(api)
    assert api.calls[-1][1].startswith(
        'https://api.limitless.exchange/markets/' + SYMBOL + '/user-orders?'
    )
    assert api.params() == {
        'statuses': ['LIVE', 'MATCHED', 'CANCELED', 'UNMATCHED'],
        'limit': ['2'],
    }
    report = json.loads(capsys.readouterr().out)
    assert report['count'] == 2
    assert report['possiblyTruncated']
    assert report['instId'] == SYMBOL
    assert report['decimals'] == 6
    assert report['quantityUnit'] == 'raw'
    assert 'data' not in report
    (file,) = tmp_path.glob('vt-*.json')
    raw = file.read_text()
    assert 'private' not in raw
    assert 'ownerId' not in raw
    assert 'signature' not in raw
    items = json.loads(raw)['data']
    assert [v['status'] for v in items] == ['LIVE', 'CANCELED']
    assert items[1]['orderId'] == CANCELED['id']
    assert items[1]['clientOrderId'] == 'batch-2'
    assert items[1]['remainingSize'] == '125000.5'
    assert items[1]['outcome'] == NO


@pytest.mark.parametrize('status', ['MATCHED', 'UNMATCHED'])
def test_filtered_orders(api: Wire, capsys: pytest.CaptureFixture[str], status: str) -> None:
    api.reply(DATA, PROFILE, [OPEN_ORDER | {'status': status}])
    assert run(ARCHIVE + ' --statuses matched --statuses unmatched', '') == 0
    verify(api)
    assert api.params() == {'statuses': ['MATCHED', 'UNMATCHED'], 'limit': ['200']}
    report = json.loads(capsys.readouterr().out)
    assert not report['possiblyTruncated']
    assert report['data'][0]['status'] == status


def test_empty_orders(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    api.reply(DATA, PROFILE, [])
    assert run(ARCHIVE, '') == 0
    assert json.loads(capsys.readouterr().out)['data'] == []


@pytest.mark.parametrize(
    'orders',
    [
        [CANCELED],
        [OPEN_ORDER, OPEN_ORDER],
        [OPEN_ORDER, OPEN_ORDER | {'id': CANCELED['id'], 'createdAt': '2026-12-30T00:00:00Z'}],
        *[
            [OPEN_ORDER | patch]
            for patch in (
                {'type': 'DAY'},
                {'marketId': '1'},
                {'id': 'bad'},
                {'ownerId': -1},
                {'side': 0},
                {'price': '1.2'},
                {'token': '77777'},
                {'createdAt': 'bad'},
                {'remainingSize': '10000001'},
                {'originalSize': '-1'},
            )
        ],
    ],
)
def test_reject_mismatched_orders(api: Wire, orders: list[Row]) -> None:
    api.reply(DATA, PROFILE, orders)
    assert run(ARCHIVE + ' --statuses live', '') == 1


@pytest.mark.parametrize('flags', ['--limit 201', '--limit 0', '--statuses live --statuses live'])
def test_reject_invalid_filters(api: Wire, flags: str) -> None:
    with pytest.raises(SystemExit):
        run(ARCHIVE + ' ' + flags, '')
    assert not api.calls
