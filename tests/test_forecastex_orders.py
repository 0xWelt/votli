"""Reconcile a broker order, preserving event netting and stale snapshot semantics."""

import json
from typing import TYPE_CHECKING

import pytest

from votli.core import transport

from tests.helpers import run
from tests.test_forecastex import DETAIL, KEY, PREFIX, login
from tests.test_forecastex_account import ACC, INFO, STATUS


if TYPE_CHECKING:
    from votli.core.values import Row

    from tests.rest_helpers import Wire


TRADE = PREFIX + 'trade '
ORDER = TRADE + 'get-order' + ACC + KEY
DIRECT = ORDER + ' --order-id 89'
CLIENT = ORDER + ' --client-id ref45'
OPEN = TRADE + 'get-open-orders' + ACC + KEY
HISTORY = TRADE + 'get-order-history' + ACC + KEY
FILLS = TRADE + 'get-fills' + ACC + KEY
LIVE: Row = {
    'acct': 'U101',
    'account': 'U101',
    'conid': 409,
    'orderId': 89,
    'side': 'BUY',
    'secType': 'OPT',
    'listingExchange': 'FORECASTX',
    'status': 'Submitted',
    'remainingQuantity': 3.0,
    'filledQuantity': 2.0,
    'totalSize': 5.0,
    'order_ref': 'ref45',
}
REPORT: Row = {
    'order_id': '89',
    'conid': 409,
    'account': 'U101',
    'listing_exchange': 'FORECASTX',
    'side': 'B',
    'order_status': 'Submitted',
    'total_size': '5.0',
    'cum_fill': '2.0',
    'cannot_cancel_order': False,
    'order_type': 'LIMIT',
    'tif': 'DAY',
    'server_id': 'private',
}
FILL: Row = {
    'conid': 409,
    'account': 'U101',
    'accountCode': 'U101',
    'execution_id': 'a.1',
    'order_ref': 'ref45',
    'side': 'B',
    'price': '0.89',
    'size': 5,
    'listing_exchange': 'FORECASTX',
    'submitter': 'private',
}
SNAP: Row = {
    'snapshot': True,
    'orders': [
        LIVE,
        LIVE | {'orderId': 90, 'order_ref': 'ref46', 'status': 'Cancelled'},
        {'conid': 311, 'account': 'U102'},
    ],
}


@pytest.fixture
def api(monkeypatch: pytest.MonkeyPatch) -> Wire:
    return login(monkeypatch)


def prepare(api: Wire, *replies: object) -> None:
    for response in replies:
        api.reply(STATUS, INFO, DETAIL, response)


def test_query(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    prepare(api, REPORT, SNAP)
    for cmd in (DIRECT, CLIENT):
        assert run(cmd, '') == 0
        out = capsys.readouterr().out
        assert 'private' not in out
        result = json.loads(out)
        assert result['orderId'] == '89'
        assert result['filled'] == '2'
        assert result['orderStatus'] == 'Submitted'
    assert api.calls[3][1].endswith('/iserver/account/order/status/89')
    assert api.calls[-1][1].endswith('/iserver/account/orders')


def test_snapshots(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    prepare(
        api,
        SNAP,
        SNAP,
        {'orders': []},
        SNAP | {'orders': [LIVE, LIVE | {'orderId': 91}]},
        {'orders': [], 'snapshot': True},
    )
    assert run(OPEN, '') == 0
    assert len(json.loads(capsys.readouterr().out)['data']) == 1
    assert run(HISTORY, '') == 0
    assert len(json.loads(capsys.readouterr().out)['data']) == 2
    assert run(OPEN, '') == 6
    assert run(CLIENT, '') == 6
    assert run(CLIENT, '') == 6
    assert not api.queue


@pytest.mark.parametrize(
    'diff',
    [
        {'conid': 410},
        {'order_id': 91},
        {'account': 'X'},
        {'side': 'S'},
        {'listing_exchange': 'CME'},
        {'cum_fill': 6},
        {'order_status': 'Filled'},
    ],
)
def test_uncertain_detail(api: Wire, diff: Row) -> None:
    prepare(api, REPORT | diff)
    assert run(DIRECT, '') == 6


def test_uncached(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    for cmd in (DIRECT + ' --client-id ref45', ORDER):
        with pytest.raises(SystemExit) as exc:
            run(cmd, '')
        assert exc.value.code == 2
    assert not api.calls
    capsys.readouterr()
    prepare(api, transport.Response(503, b'{"error":"private"}'))
    assert run(DIRECT, '') == 6
    assert 'private' not in capsys.readouterr().out
    assert len(api.calls) == 4


def test_netting(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    net = FILL | {'side': 'N', 'execution_id': 'a.2'}
    pair = net | {'conid': 410, 'execution_id': 'a.3'}
    prepare(api, [FILL, net, pair, {'conid': 311, 'account': 'U102'}])
    assert run(FILLS + ' --days 7', '') == 0
    out = capsys.readouterr().out
    assert 'private' not in out
    assert 'U102' not in out
    data = json.loads(out)['data']
    assert [(r['outcome'], r['kind']) for r in data] == [
        ('YES', 'purchase'),
        ('YES', 'netting'),
        ('NO', 'netting'),
    ]
    assert api.params() == {'days': ['7']}


@pytest.mark.parametrize(
    'records',
    [
        [FILL, FILL],
        [FILL | {'accountCode': 'U102'}],
        [FILL | {'side': 'S'}],
        [FILL | {'exchange': 'CME', 'listing_exchange': 'CME'}],
    ],
)
def test_ambiguous_fills(api: Wire, records: list[Row]) -> None:
    prepare(api, records)
    assert run(FILLS, '') != 0


def test_snapshot_cap(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    large = {'snapshot': True, 'orders': [LIVE] + [{'conid': 643}] * 999}
    prepare(api, large, large)
    assert run(CLIENT, '') == 6
    capsys.readouterr()
    assert run(OPEN, '') == 6
    result = json.loads(capsys.readouterr().out)
    assert result['possiblyTruncated'] is True
    assert result['data'][0]['orderId'] == '89'


def test_bad_remaining(api: Wire) -> None:
    prepare(api, REPORT | {'size': '2.0'}, REPORT | {'cum_fill': '5'})
    assert run(DIRECT, '') == 6
    assert run(DIRECT, '') == 6
