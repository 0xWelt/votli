"""HTX V5 strategy references, distinct from the resulting regular orders."""

import json

import pytest

from tests.helpers import run
from tests.rest_helpers import Wire
from tests.test_htx import BAR, MODE, SPEC, SYM, TICK, P, ok, v5


LOOKUP = P + 'trade get-algo-order --symbol BTC-USDT --algo-id 45'
CANCEL = P + 'trade cancel-algo-order --symbol BTC-USDT --algo-id 45'
ALGO = {
    'contract_code': SYM,
    'type': 'sl',
    'algo_id': '45',
    'algo_client_order_id': '98',
    'position_side': 'long',
    'state': 'active',
    'margin_mode': 'cross',
    'sl_trigger_price': '88',
    'private': 'omit',
}
ACK = {'code': 200, 'algo_id': '45'}


@pytest.fixture
def api(monkeypatch: pytest.MonkeyPatch) -> Wire:
    conn = Wire(monkeypatch, 'htx', 'api.hbdm.com')
    conn.login()
    return conn


@pytest.mark.parametrize(
    ('flag', 'family'),
    [
        (' --algo-type sl', 'sl'),
        (' --algo-type tp', 'tp'),
        (' --algo-type tpsl', 'tpsl'),
        (' --trigger', 'trigger'),
        (' --trailing', 'trailing_stop'),
    ],
)
def test_typed_read_and_cancel(
    api: Wire, flag: str, family: str, capsys: pytest.CaptureFixture[str]
) -> None:
    plan = ALGO | {'type': family}
    api.reply(v5([plan | {'state': 'effective', 'relation_order_id': '117'}]))
    assert run(LOOKUP + flag, '') == 0
    (data,) = json.loads(capsys.readouterr().out)['data']
    assert data['algoId'] == '45'
    assert data['relation_order_id'] == '117'
    assert 'private' not in data
    assert api.params(0)['type'] == [family]
    assert api.params(0)['algo_id'] == ['45']
    api.reply(ok([SPEC]), TICK, ok([BAR]), v5(MODE), v5(plan), v5([ACK]))
    assert run(CANCEL + flag) == 0
    assert api.calls[-1][0] == 'POST'
    assert '/v5/algo/cancel_orders?' in api.calls[-1][1]
    assert json.loads(api.calls[-1][3]) == [{'contract_code': SYM, 'algo_id': '45'}]
    (item,) = json.loads(capsys.readouterr().out)['results']
    assert item['lookup'] == 'vt ' + LOOKUP + flag


def test_lookup_client(api: Wire) -> None:
    api.reply(v5(ALGO), v5([ALGO, ALGO]), v5(ALGO | {'algo_client_order_id': '83'}))
    cmd = LOOKUP.replace('--algo-id 45', '--algo-client-id 98 --algo-type sl')
    assert run(cmd, '') == 0
    assert api.params(0)['algo_client_order_id'] == ['98']
    assert 'algo_id' not in api.params(0)
    assert run(cmd, '') == 1
    assert run(cmd, '') == 1


def test_selectors(api: Wire) -> None:
    for cmd in [
        LOOKUP,
        CANCEL,
        LOOKUP + ' --algo-type tp --trigger',
        CANCEL + ' --algo-type sl --trailing',
    ]:
        with pytest.raises(SystemExit):
            run(cmd, '')
    assert run(CANCEL + ' --algo-type tp', '') == 0
    assert run('trade get-algo-order --symbol BTC-USDT-SWAP --algo-id 45 --algo-type tp', '') == 3
    assert not api.calls


@pytest.mark.parametrize(
    'bad',
    [
        {'type': 'tp'},
        {'contract_code': 'ETH-USDT'},
        {'contract_type': 'week'},
        {'state': 'effective'},
        {'algo_id': '99'},
        {'position_side': 'both'},
    ],
)
def test_wrong_target(api: Wire, bad: dict[str, object]) -> None:
    api.reply(ok([SPEC]), TICK, ok([BAR]), v5(MODE), v5(ALGO | bad))
    assert run(CANCEL + ' --algo-type sl') == 1
    assert all(c[0] == 'GET' for c in api.calls)


@pytest.mark.parametrize(
    'reply',
    [
        TimeoutError(),
        v5([ACK, ACK]),
        v5([ACK | {'code': 404}]),
        v5([ACK | {'algo_id': '11'}]),
        v5([]),
    ],
)
def test_unknown_cancel(api: Wire, capsys: pytest.CaptureFixture[str], reply: object) -> None:
    api.reply(ok([SPEC]), TICK, ok([BAR]), v5(MODE), v5(ALGO), reply)
    assert run(CANCEL + ' --algo-type sl') == 6
    (item,) = json.loads(capsys.readouterr().out)['results']
    assert item['lookup'] == 'vt ' + LOOKUP + ' --algo-type sl'
    assert sum(c[0] == 'POST' for c in api.calls) == 1
