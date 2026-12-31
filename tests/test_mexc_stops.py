"""Scope and reconcile MEXC TP/SL plans without using ordinary order IDs."""

import json
from unittest.mock import AsyncMock

import pytest

from votli.cex.mexc import stops

from tests.helpers import run
from tests.rest_helpers import Wire
from tests.test_mexc import POS, SPEC, SYM, TICK, F, good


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


SIZE = ' --symbol BTC_USDT --quantity 2 --position-side short --margin-mode cross --unit contract'
TP = F + 'trade place-algo-order' + SIZE + ' --tp 47000 --tp-type mark'
SL = F + 'trade place-algo-order' + SIZE + ' --sl 54000 --sl-limit 54200'
AMEND = F + 'trade amend-algo-order' + SIZE + ' --algo-id 62 --tp 46000'
PLAN = STOP | {
    'positionId': 9,
    'positionType': 2,
    'orderId': 0,
    'vol': 2,
    'volType': 1,
    'profitLossVolType': 'SAME',
    'takeProfitReverse': 2,
    'takeProfitType': 0,
}


def preflight(api: Wire, plans: object, *replies: object) -> None:
    api.reply(good(SPEC), good(TICK), good(1), good([POS]), good(plans), *replies)


def test_offline_position_stop(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    assert run(TP, '') == 0
    output = json.loads(capsys.readouterr().out)
    assert output['scope'] == 'tp_sl'
    assert output['nativeOrder']['profitTrend'] == 2
    assert 'algoClOrdId' not in output['order']
    assert run(TP + ' --sl 54000', '') == 3
    assert run(AMEND + ' --tp-limit 47000', '') == 3
    assert not api.calls


@pytest.mark.parametrize('cmd', [TP, SL])
def test_position_stop(api: Wire, cmd: str, capsys: pytest.CaptureFixture[str]) -> None:
    preflight(api, [PLAN | {'positionId': 12}], good([{'id': 71, 'symbol': SYM, 'errorCode': 0}]))
    assert run(cmd) == 0
    assert api.calls[-1][1].endswith('/stoporder/place')
    payload = api.body()
    assert payload['positionId'] == 9
    assert payload['takeProfitReverse'] == payload['stopLossReverse'] == 2
    assert payload['vol'] == '2'
    assert payload['volType'] == 1
    assert 'externalOid' not in payload
    if cmd == TP:
        assert payload['takeProfitPrice'] == '47000'
        assert payload['profitTrend'] == 2
        assert 'stopLossPrice' not in payload
    else:
        assert payload['stopLossPrice'] == '54000'
        assert payload['lossTrend'] == 1
        assert payload['stopLossType'] == 1
        assert payload['stopLossOrderPrice'] == '54200'
    (result,) = json.loads(capsys.readouterr().out)['results']
    assert result['algoId'] == '71'
    assert result['lookup'].endswith('get-algo-order --symbol BTC_USDT --algo-id 71')
    assert len(api.calls) == 6


def test_reprice(api: Wire) -> None:
    preflight(api, [PLAN], {'success': True, 'code': 0})
    assert run(AMEND) == 0
    assert api.calls[-1][1].endswith('/stoporder/change_plan_price')
    assert api.body() == {'stopPlanOrderId': 62, 'takeProfitPrice': '46000', 'profitTrend': 1}
    assert sum(c[0] == 'POST' for c in api.calls) == 1


@pytest.mark.parametrize(
    ('cmd', 'change'),
    [
        (TP, {'vol': 3}),
        (TP, {'volType': 2}),
        (AMEND, {'positionId': 12}),
        (AMEND, {'vol': 3}),
        (AMEND, {'profitLossVolType': 'SEPARATE'}),
        (AMEND, {'stopLossPrice': '54000'}),
        (AMEND, {'takeProfitType': 1}),
        (AMEND, {'takeProfitType': False}),
        (AMEND, {'takeProfitReverse': 1}),
        (AMEND, {'orderId': 123}),
        (AMEND, {'positionType': 1}),
        (AMEND, {'state': 2}),
    ],
)
def test_stop_guard(api: Wire, cmd: str, change: dict[str, object]) -> None:
    preflight(api, [PLAN | change])
    assert run(cmd) == 1
    assert len(api.calls) == 5
    assert all(c[0] == 'GET' for c in api.calls)


@pytest.mark.parametrize(
    'reply',
    [
        TimeoutError(),
        good([{'id': 20, 'symbol': 'ETH_USDT'}]),
        good([{'id': 20, 'symbol': SYM, 'errorCode': 5}]),
        good([]),
        good([{'orderId': 22, 'symbol': SYM}]),
    ],
)
def test_unknown_stop(api: Wire, capsys: pytest.CaptureFixture[str], reply: object) -> None:
    preflight(api, [], reply)
    assert run(TP) == 6
    (item,) = json.loads(capsys.readouterr().out)['results']
    assert item['lookup'].endswith('get-open-algo-orders --symbol BTC_USDT')
    assert 'algoClOrdId' not in item
    assert len(api.calls) == 6
