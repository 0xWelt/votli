"""MEXC plan lifetime, native triggers and family-scoped lookups."""

import json
from unittest.mock import AsyncMock

import pytest

from votli.exchanges.mexc import plans

from tests.helpers import run
from tests.rest_helpers import Wire
from tests.test_mexc import LEVEL, POS, SPEC, SYM, TICK, F, good


BASE = (
    F
    + 'trade place-trigger-order --symbol BTC_USDT --quantity 2 --unit contract --margin-mode cross --position-side short --trigger-direction up --trigger-price 52000 --trigger-type mark '
)
OPEN = BASE + '--side sell --order-type market --validity-hours 24'
CLOSE = BASE + '--side buy --reduce-only --order-type limit --price 52200 --validity-hours 168'
LOOKUP = F + 'trade get-algo-order --symbol BTC_USDT --algo-id 81 --trigger'
CANCEL = F + 'trade cancel-algo-order --symbol BTC_USDT --algo-id 81 --trigger'
PENDING = {
    'id': '81',
    'symbol': SYM,
    'positionMode': 1,
    'state': 1,
    'private': 'hidden',
    'triggerPrice': 52000,
    'vol': 2,
}


@pytest.fixture
def api(monkeypatch: pytest.MonkeyPatch) -> Wire:
    monkeypatch.setattr(plans, 'sleep', AsyncMock())
    conn = Wire(monkeypatch, 'mexc', 'api.mexc.com')
    conn.login()
    return conn


def test_validity(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    assert run(OPEN, '') == 0
    data = json.loads(capsys.readouterr().out)
    assert data['validityHours'] == 24
    assert data['order']['executeCycle'] == 1
    assert 'leverage' not in data['order']
    with pytest.raises(SystemExit):
        run(OPEN.split(' --validity-hours')[0], '')
    assert run(OPEN.replace('hours 24', 'hours 12'), '') == 3
    assert run(OPEN.replace('mexc', 'gate'), '') == 3
    assert not api.calls


@pytest.mark.parametrize('command', [OPEN, CLOSE])
def test_trigger(api: Wire, command: str, capsys: pytest.CaptureFixture[str]) -> None:
    api.reply(
        good(SPEC),
        good(TICK),
        good(1),
        good([LEVEL if command == OPEN else POS]),
        good(SPEC),
        good(TICK),
        good('81'),
    )
    assert run(command) == 0
    record = json.loads(capsys.readouterr().out)
    assert record['lookup'] == 'vt ' + LOOKUP
    assert 'algoClOrdId' not in record
    assert len(api.calls) == 7
    assert api.calls[-1][1].endswith('/planorder/place/v2')
    assert sum(c[0] == 'POST' for c in api.calls) == 1
    payload = api.body()
    assert payload['trend'] == 2
    assert payload['triggerPrice'] == '52000'
    assert payload['triggerType'] == 1
    assert payload['positionMode'] == 1
    assert 'externalOid' not in payload
    if command == OPEN:
        assert payload['side'] == 3
        assert payload['orderType'] == 5
        assert payload['leverage'] == 7
        assert 'price' not in payload
    else:
        assert payload['side'] == 2
        assert payload['orderType'] == 1
        assert payload['price'] == '52200'
        assert payload['executeCycle'] == 2
        assert 'positionId' not in payload


def test_moved_trigger(api: Wire) -> None:
    api.reply(
        good(SPEC),
        good(TICK),
        good(1),
        good([LEVEL]),
        good(SPEC),
        good(TICK | {'fairPrice': 53000}),
    )
    assert run(OPEN) == 1
    assert all(i[0] == 'GET' for i in api.calls)


def test_unconfirmed_trigger(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    api.reply(
        good(SPEC), good(TICK), good(1), good([LEVEL]), good(SPEC), good(TICK), TimeoutError()
    )
    assert run(OPEN) == 6
    lookup = json.loads(capsys.readouterr().out)['lookup']
    assert lookup.endswith('get-open-algo-orders --symbol BTC_USDT --trigger')
    api.reply(good([PENDING]))
    assert run(lookup.removeprefix('vt '), '') == 0
    assert api.params(-1)['states'] == ['1']
    assert '/planorder/list/orders?' in api.calls[-1][1]
    result = json.loads(capsys.readouterr().out)
    assert result['possiblyTruncated']
    assert result['scope'] == 'trigger'
    assert len(api.calls) == 8


def test_lookup_and_cancel(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    api.reply(good([PENDING | {'state': 3, 'orderId': 77}]))
    assert run(LOOKUP, '') == 0
    result = json.loads(capsys.readouterr().out)['data'][0]
    assert result['algoId'] == '81'
    assert result['orderId'] == 77
    assert 'private' not in result
    assert 'states' not in api.params(0)
    api.reply(good(SPEC), good(TICK), good(1), good([PENDING]), {'success': True, 'code': 0})
    assert run(CANCEL) == 0
    assert api.calls[-1][1].endswith('/planorder/cancel')
    assert json.loads(api.calls[-1][3]) == [{'symbol': SYM, 'orderId': '81'}]
    assert json.loads(capsys.readouterr().out)['results'][0]['lookup'] == 'vt ' + LOOKUP


@pytest.mark.parametrize(
    'other', [{'state': 2}, {'id': 2, 'orderId': 81}, {'positionMode': 2}, {'symbol': 'ETH_USDT'}]
)
def test_wrong_target(api: Wire, other: dict[str, object]) -> None:
    api.reply(good(SPEC), good(TICK), good(1), good([PENDING | other]))
    assert run(CANCEL) == 1
    assert all(c[0] == 'GET' for c in api.calls)


TRAIL = (
    F
    + 'trade place-trailing-stop --symbol BTC_USDT --quantity 2 --unit contract --margin-mode cross --position-side short --trigger-type index --callback-distance 52.1'
)
T_CANCEL = CANCEL.replace('--trigger', '--trailing')
T_LOOKUP = LOOKUP.replace('--trigger', '--trailing')


def test_trail_preview(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    assert run(TRAIL, '') == 0
    body = json.loads(capsys.readouterr().out)['order']
    assert body['backType'] == 2
    assert body['backValue'] == '52.1'
    assert 'activePrice' not in body
    assert body['side'] == 2
    assert body['trend'] == 3
    assert run(TRAIL.replace('callback-distance', 'callback-pct'), '') == 3
    assert not api.calls


@pytest.mark.parametrize('outcome', [good('81'), TimeoutError()])
def test_trail_submit(api: Wire, capsys: pytest.CaptureFixture[str], outcome: object) -> None:
    api.reply(
        good(SPEC),
        good(TICK),
        good(2),
        good([POS | {'leverage': 6}]),
        good(SPEC),
        good(TICK),
        outcome,
    )
    code = run(TRAIL + ' --position-mode one-way --activation-price 45000')
    assert code == (6 if isinstance(outcome, Exception) else 0)
    result = json.loads(capsys.readouterr().out)
    if code == 0:
        assert result['lookup'] == 'vt ' + T_LOOKUP
    else:
        assert result['lookup'].endswith('get-open-algo-orders --symbol BTC_USDT --trailing')
    assert len(api.calls) == 7
    assert api.calls[-1][1].endswith('/trackorder/place')
    assert api.body() == {
        'symbol': SYM,
        'positionMode': 2,
        'openType': 2,
        'leverage': 6,
        'side': 2,
        'vol': '2',
        'backType': 2,
        'backValue': '52.1',
        'activePrice': '45000',
        'trend': 3,
        'reduceOnly': True,
    }


def test_trail_lifecycle(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    api.reply(
        good([PENDING | {'id': 52, 'state': 0}]), good([PENDING]), good([]), good([]), good([])
    )
    assert run(T_LOOKUP, '') == 0
    result = json.loads(capsys.readouterr().out)
    assert result['scope'] == 'trailing'
    assert result['data'][0]['algoId'] == '81'
    for i in range(5):
        assert '/trackorder/list/orders?' in api.calls[i][1]
        assert api.params(i)['states'] == [str(i)]
    api.reply(
        good(SPEC),
        good(TICK),
        good(1),
        good([PENDING | {'state': 0}]),
        good([]),
        {'success': True, 'code': 0},
    )
    assert run(T_CANCEL) == 0
    assert api.calls[-1][1].endswith('/trackorder/cancel')
    assert api.body() == {'symbol': SYM, 'trackOrderId': 81}
    assert json.loads(capsys.readouterr().out)['results'][0]['lookup'] == 'vt ' + T_LOOKUP


@pytest.mark.parametrize('case', ['position', 'grid', 'leverage', 'moved'])
def test_trail_guard(api: Wire, case: str) -> None:
    pos = POS | {'leverage': 3}
    if case == 'position':
        pos['holdVol'] = 2
    if case == 'leverage':
        pos.pop('leverage')
    api.reply(
        good(SPEC), good(TICK), good(1), good([pos]), good(SPEC), good(TICK | {'indexPrice': 44500})
    )
    cmd = TRAIL.replace('52.1', '52.15') if case == 'grid' else TRAIL
    assert run(cmd + ' --activation-price 45000') == 1
    assert all(c[0] == 'GET' for c in api.calls)


def test_trail_changed_state(api: Wire) -> None:
    api.reply(good(SPEC), good(TICK), good(1), good([PENDING | {'state': 0}]), good([PENDING]))
    assert run(T_CANCEL) == 1
    assert all(c[0] == 'GET' for c in api.calls)
