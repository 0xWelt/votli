"""HTX V5 strategy references, distinct from the resulting regular orders."""

import json

import pytest

from tests.helpers import run
from tests.rest_helpers import Wire
from tests.test_htx import BAR, MODE, NET, POS, SPEC, SYM, TICK, HTXOrders, P, ok, v5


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
    monkeypatch.setattr(HTXOrders, 'new_id', staticmethod(lambda: '98'))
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


SIZE = ' --symbol BTC-USDT --margin-mode cross --position-side long --quantity 2 --unit contract'
PROTECT = P + 'trade place-algo-order' + SIZE
ACCEPTED = {'algo_id': '45', 'algo_client_order_id': '98'}
LONG = POS | {'position_side': 'long'}


@pytest.mark.parametrize(
    ('args', 'kind'), [(' --tp 120 --tp-type mark --tp-limit 119', 'tp'), (' --sl 85', 'sl')]
)
def test_protection(api: Wire, capsys: pytest.CaptureFixture[str], args: str, kind: str) -> None:
    api.reply(ok([SPEC]), TICK, ok([BAR]), v5(MODE), v5([LONG]), v5([ACCEPTED]))
    assert run(PROTECT + args) == 0
    assert len(api.calls) == 6
    assert api.calls[-1][0] == 'POST'
    assert '/v5/algo/order?' in api.calls[-1][1]
    body = api.body()
    assert body['type'] == kind
    assert body['side'] == 'sell'
    assert body['position_side'] == 'long'
    assert body['volume'] == '2'
    assert body['algo_client_order_id'] == '98'
    if kind == 'tp':
        assert body['tp_trigger_price_type'] == 'mark'
        assert body['tp_order_price'] == '119'
        assert body['tp_type'] == 'limit'
        assert 'sl_type' not in body
    else:
        assert body['sl_trigger_price_type'] == 'last'
        assert body['sl_type'] == 'market'
        assert 'sl_order_price' not in body
    (result,) = json.loads(capsys.readouterr().out)['results']
    assert result['lookup'] == 'vt ' + LOOKUP + ' --algo-type ' + kind


def test_protection_scope(api: Wire) -> None:
    assert run(PROTECT + ' --tp 120 --sl 90', '') == 3
    assert not api.calls
    api.reply(ok([SPEC]), TICK, ok([BAR]), v5(MODE), v5([LONG | {'available': '1'}]))
    assert run(PROTECT + ' --tp 120') == 1
    assert all(c[0] == 'GET' for c in api.calls)


@pytest.mark.parametrize(
    'receipt',
    [
        v5([ACCEPTED, ACCEPTED]),
        v5([ACCEPTED | {'algo_client_order_id': '44'}]),
        v5([ACCEPTED | {'type': 'tp'}]),
        v5([]),
        TimeoutError(),
    ],
)
def test_unverified_position_stop(
    api: Wire, capsys: pytest.CaptureFixture[str], receipt: object
) -> None:
    api.reply(ok([SPEC]), TICK, ok([BAR]), v5(NET), v5([POS]), receipt)
    assert run(PROTECT + ' --sl 80 --position-mode one-way') == 6
    assert api.body()['position_side'] == 'both'
    (result,) = json.loads(capsys.readouterr().out)['results']
    assert (
        result['lookup']
        == 'vt ' + LOOKUP.replace('--algo-id 45', '--algo-client-id 98') + ' --algo-type sl'
    )
    assert len(api.calls) == 6


TRIGGER = (
    P
    + 'trade place-trigger-order'
    + SIZE
    + ' --order-type limit --price 115 --trigger-price 110 --trigger-type last --trigger-direction up'
)
BUY = TRIGGER + ' --side buy'
SELL = TRIGGER + ' --side sell --reduce-only'


def test_trigger_discovery(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    assert run(P + 'capabilities', '') == 0
    caps = json.loads(capsys.readouterr().out)['venues']['htx']
    assert caps['triggerOrderTypes'] == ['limit']
    assert caps['triggerPriceTypes'] == ['last']
    assert caps['triggerCloseModes'] == ['hedge']
    with pytest.raises(SystemExit) as exc:
        run(P + 'trade place-trigger-order --help', '')
    assert exc.value.code == 0
    usage = ' '.join(capsys.readouterr().out.split())
    assert '--trigger-type <last>' in usage
    assert '--order-type <limit>' in usage
    assert run(BUY, '') == 0
    assert 'infers' in json.loads(capsys.readouterr().out)['warning']
    for cmd in [
        BUY.replace('last', 'mark'),
        BUY.replace('limit --price 115', 'market'),
        SELL + ' --position-mode one-way',
    ]:
        assert run(cmd) == 3
    assert not api.calls


@pytest.mark.parametrize('cmd', [BUY, SELL])
def test_trigger_request(api: Wire, cmd: str, capsys: pytest.CaptureFixture[str]) -> None:
    prices = [ok([SPEC]), TICK, ok([BAR])]
    api.reply(*prices, v5(MODE), *([v5([LONG])] if cmd == SELL else []), *prices, v5([ACCEPTED]))
    assert run(cmd) == 0
    report = json.loads(capsys.readouterr().out)
    assert report['lookup'] == 'vt ' + LOOKUP + ' --trigger'
    assert sum(c[0] == 'POST' for c in api.calls) == 1
    assert '/v5/algo/order?' in api.calls[-1][1]
    assert api.body() == {
        'contract_code': SYM,
        'side': 'buy' if cmd == BUY else 'sell',
        'margin_mode': 'cross',
        'position_side': 'long',
        'type': 'trigger',
        'algo_client_order_id': '98',
        'volume': '2',
        'price': '115',
        'trigger_price': '110',
        'trigger_price_type': 'last',
    }


def test_trigger_moved(api: Wire) -> None:
    api.reply(
        ok([SPEC]),
        TICK,
        ok([BAR]),
        v5(MODE),
        ok([SPEC]),
        TICK | {'tick': {'close': 112}},
        ok([BAR]),
    )
    assert run(BUY) == 1
    assert all(c[0] == 'GET' for c in api.calls)


TRAIL = (
    P
    + 'trade place-trailing-stop'
    + SIZE
    + ' --callback-pct 5 --price-match optimal_10 --trigger-type native'
)


def test_native_tracking(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    assert run(TRAIL, '') == 0
    result = json.loads(capsys.readouterr().out)
    assert result['triggerType'] == 'native'
    assert result['referencePriceType'] == 'last'
    assert result['order']['callback_rate'] == '0.05'
    assert 'active_price' not in result['order']
    for flag in (' --price-match optimal_10', ' --trigger-type native'):
        with pytest.raises(SystemExit):
            run(TRAIL.replace(flag, ''), '')
    for cmd in [
        TRAIL.replace('native', 'last'),
        TRAIL.replace('callback-pct', 'callback-distance'),
    ]:
        assert run(cmd, '') == 3
    assert not api.calls


@pytest.mark.parametrize('one_way', [False, True])
def test_submit_trail(api: Wire, capsys: pytest.CaptureFixture[str], *, one_way: bool) -> None:
    prices = [ok([SPEC]), TICK, ok([BAR])]
    api.reply(
        *prices,
        v5(NET if one_way else MODE),
        v5([POS if one_way else LONG]),
        *prices,
        v5([ACCEPTED]),
    )
    cmd = TRAIL + ' --activation-price 120' + (' --position-mode one-way' if one_way else '')
    assert run(cmd) == 0
    assert sum(c[0] == 'POST' for c in api.calls) == 1
    body = api.body()
    assert body['type'] == 'trailing_stop'
    assert body['position_side'] == ('both' if one_way else 'long')
    assert body['reduce_only'] is one_way
    assert body['side'] == 'sell'
    assert body['active_price'] == '120'
    assert body['order_price_type'] == 'optimal_10'
    assert body['callback_rate'] == '0.05'
    assert 'trigger_price_type' not in body
    report = json.loads(capsys.readouterr().out)
    assert report['lookup'] == 'vt ' + LOOKUP + ' --trailing'


def test_wrong_trail_position(api: Wire) -> None:
    api.reply(ok([SPEC]), TICK, ok([BAR]), v5(MODE), v5([LONG | {'direction': 'sell'}]))
    assert run(TRAIL) == 1
    assert all(c[0] == 'GET' for c in api.calls)
