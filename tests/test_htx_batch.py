"""V5 order batches have an independent result for each client ID."""

import json

import pytest

from votli.exchanges.htx.trade import HTXOrders

from tests.helpers import run
from tests.rest_helpers import Wire
from tests.test_htx import BAR, MODE, NET, POS, SPEC, SYM, TICK, P, ok, v5, verify


CMD = (
    P
    + 'trade place-batch-orders --symbol BTC-USDT --unit contract --margin-mode cross --side buy --position-side long --order 100 1 103 97 --order 99 2'
)
PREFLIGHT = [ok([SPEC]), TICK, ok([BAR])]
A = {'order_id': '1001', 'client_order_id': '45', 'code': 200}
B = {'order_id': 1002, 'client_order_id': '46', 'code': 200}
FAILED = {'client_order_id': '46', 'code': 1067}


@pytest.fixture
def api(monkeypatch: pytest.MonkeyPatch) -> Wire:
    ids = iter(['45', '46'] * 3)
    monkeypatch.setattr(HTXOrders, 'new_id', staticmethod(lambda: next(ids)))
    conn = Wire(monkeypatch, 'htx', 'api.hbdm.com')
    conn.login()
    return conn


def test_pair(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    assert run(P + 'capabilities', '') == 0
    caps = json.loads(capsys.readouterr().out)['venues']['htx']
    assert caps['batchLimit'] is None
    assert caps['batchProtection']
    assert caps['batchTimeInForce'] == ['gtc', 'ioc', 'fok']
    cmd = CMD + ' --time-in-force fok'
    assert run(cmd, '') == 0
    assert not api.calls
    preview = json.loads(capsys.readouterr().out)
    assert not preview['batchLimitChecked']
    assert preview['attachedProtection'] == ['tp_sl', 'none']
    api.reply(*PREFLIGHT, v5(MODE), v5([B, A]))
    assert run(cmd) == 0
    verify(api)
    assert '/v5/trade/batch_orders?' in api.calls[-1][1]
    shared = {
        'contract_code': SYM,
        'side': 'buy',
        'position_side': 'long',
        'margin_mode': 'cross',
        'type': 'limit',
        'time_in_force': 'fok',
    }
    assert (
        json.loads(api.calls[-1][3])
        == preview['nativeOrders']
        == [
            shared
            | {
                'price': '100',
                'volume': '1',
                'client_order_id': '45',
                'tp_trigger_price': '103',
                'sl_trigger_price': '97',
                'tp_trigger_price_type': 'last',
                'sl_trigger_price_type': 'last',
                'sl_type': 'market',
                'tp_type': 'market',
                'price_protect': False,
            },
            shared | {'price': '99', 'volume': '2', 'client_order_id': '46'},
        ]
    )
    result = json.loads(capsys.readouterr().out)
    assert [r['ordId'] for r in result['results']] == ['1001', '1002']


@pytest.mark.parametrize(
    ('reply', 'code'),
    [
        (v5([FAILED, A]), 5),
        (v5([A]), 6),
        (v5([A, A]), 6),
        (v5([A, B | {'order_id': '1001'}]), 6),
        (v5([A, B | {'client_order_id': '9'}]), 6),
        (v5([A, B | {'contract_code': 'ETH-USDT'}]), 6),
        (v5([A, FAILED | {'order_id': 10}]), 6),
        (v5([A, {'order_id': '1002', 'client_order_id': '46'}]), 6),
        ({'code': 1052}, 4),
        ({'code': 1052, 'data': [A]}, 6),
        (TimeoutError(), 6),
    ],
)
def test_uncertainty(
    api: Wire, reply: object, code: int, capsys: pytest.CaptureFixture[str]
) -> None:
    api.reply(*PREFLIGHT, v5(MODE), reply)
    assert run(CMD) == code
    assert sum(c[0] == 'POST' for c in api.calls) == 1
    results = json.loads(capsys.readouterr().out)['results']
    if code == 5:
        assert [r['status'] for r in results] == ['accepted', 'rejected']
    if code == 6:
        assert '--client-id 46' in results[1]['lookup']


def test_net(api: Wire) -> None:
    cmd = CMD + ' --post-only --position-mode one-way'
    api.reply(*PREFLIGHT, v5(NET), v5([POS | {'direction': 'sell'}]))
    assert run(cmd) == 1
    assert all(c[0] == 'GET' for c in api.calls)
    api.reply(*PREFLIGHT, v5(NET), v5([POS]), v5([A, B]))
    assert run(cmd) == 0
    for i in json.loads(api.calls[-1][3]):
        assert i['type'] == 'post_only'
        assert 'time_in_force' not in i
        assert i['position_side'] == 'both'
        assert i['reduce_only'] is False


def test_duplicate_client(api: Wire, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(HTXOrders, 'new_id', staticmethod(lambda: '71'))
    assert run(CMD) == 1
    assert not api.calls
