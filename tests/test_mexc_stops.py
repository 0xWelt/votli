"""Scope and reconcile MEXC TP/SL plans without using ordinary order IDs."""

import json
from unittest.mock import AsyncMock

import pytest

from votli.cex.mexc import stops

from tests.helpers import run
from tests.rest_helpers import Wire
from tests.test_mexc import SPEC, SYM, TICK, F, good


LOOKUP = F + 'trade get-algo-order --symbol BTC_USDT --algo-id 62'
CANCEL = F + 'trade cancel-algo-order --symbol BTC_USDT --algo-id 62'
STOP = {
    'id': 62,
    'symbol': SYM,
    'positionId': 8,
    'orderId': 201,
    'placeOrderId': 0,
    'state': 1,
    'isFinished': 0,
    'takeProfitPrice': '50000',
    'private': 'omit',
}


@pytest.fixture
def api(monkeypatch: pytest.MonkeyPatch) -> Wire:
    conn = Wire(monkeypatch, 'mexc', 'api.mexc.com')
    conn.login()
    monkeypatch.setattr(stops, 'sleep', AsyncMock())
    return conn


def test_paged_lookup(
    api: Wire, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(stops, 'PAGE', 2)
    api.reply(
        good([STOP | {'id': '40', 'orderId': 62}, STOP | {'id': 41, 'placeOrderId': 62}]),
        good([STOP | {'state': 3, 'isFinished': 1, 'placeOrderId': 102}]),
    )
    assert run(LOOKUP, '') == 0
    output = json.loads(capsys.readouterr().out)
    (plan,) = output['data']
    assert output['scope'] == 'tp_sl'
    assert 'private' not in plan
    assert plan['algoId'] == '62'
    assert plan['orderId'] == 201
    assert plan['placeOrderId'] == 102
    assert plan['state'] == 3
    assert len(api.calls) == 2
    for i, (method, url, *_) in enumerate(api.calls):
        assert method == 'GET'
        assert '/stoporder/list/orders?' in url
        assert api.params(i) == {'symbol': [SYM], 'page_num': [str(i + 1)], 'page_size': ['2']}


@pytest.mark.parametrize(
    'rows',
    [
        [],
        [STOP | {'id': 201, 'orderId': 62}],
        [STOP | {'state': 2}],
        [STOP | {'isFinished': 1}],
        [STOP, STOP],
        [STOP | {'symbol': 'ETH_USDT'}],
        [STOP | {'state': True}],
    ],
)
def test_reject_target_before_cancel(api: Wire, rows: object) -> None:
    api.reply(good(SPEC), good(TICK), good(1), good(rows))
    assert run(CANCEL) == 1
    assert len(api.calls) == 4
    assert all(c[0] == 'GET' for c in api.calls)


def test_cancel_preview_and_family(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    assert run(CANCEL, '') == 0
    assert json.loads(capsys.readouterr().out)['scope'] == 'tp_sl'
    for cmd in (CANCEL + ' --trigger', CANCEL + ' --trailing'):
        assert run(cmd) == 3
    assert run(LOOKUP.replace('--algo-id', '--algo-client-id'), '') == 3
    assert not api.calls


@pytest.mark.parametrize(
    ('ack', 'code'),
    [
        ({'success': True, 'code': 0}, 0),
        (TimeoutError(), 6),
        (good([{'id': 1}]), 6),
        ({'success': False, 'code': 2001}, 4),
        ({'success': True, 'code': False}, 6),
    ],
)
def test_cancel(api: Wire, capsys: pytest.CaptureFixture[str], ack: object, code: int) -> None:
    api.reply(good(SPEC), good(TICK), good(1), good([STOP]), ack)
    assert run(CANCEL) == code
    assert api.params(3)['is_finished'] == ['0']
    assert api.params(3)['state'] == ['1']
    method, url, _, body = api.calls[-1]
    assert method == 'POST'
    assert url.endswith('/stoporder/cancel')
    assert json.loads(body) == [{'stopPlanOrderId': 62, 'symbol': SYM}]
    assert len(api.calls) == 5
    results = json.loads(capsys.readouterr().out)['results']
    assert results[0]['algoId'] == '62'
    if code != 4:
        assert results[0]['lookup'] == 'vt ' + LOOKUP
