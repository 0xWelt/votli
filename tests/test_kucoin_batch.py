"""KuCoin Classic batches are keyed by client ID, including partial replies."""

import json

import pytest

from votli.exchanges.kucoin.trade import KuCoinOrders, NativeBatchStops

from tests.helpers import run
from tests.rest_helpers import Wire
from tests.test_kucoin import MARGIN, MODE, POS, SPEC, SYM, F, good, signed


CMD = (
    F
    + 'trade place-batch-orders --symbol XBTUSDTM --side sell --position-side short --margin-mode cross --unit contract --order 100 2 --order 101 1'
)
OPEN = CMD + ' --leverage 3'
A = {'clientOid': 'a', 'orderId': '91', 'code': '200000', 'symbol': SYM}
B = A | {'clientOid': 'b', 'orderId': '92'}
FAIL = {'clientOid': 'b', 'symbol': SYM, 'code': '400100'}
PREFLIGHT = list(map(good, [SPEC, SPEC, MODE, MARGIN]))


@pytest.fixture
def api(monkeypatch: pytest.MonkeyPatch) -> Wire:
    ids = iter(['a', 'b'] * 6)
    monkeypatch.setattr(KuCoinOrders, 'new_id', staticmethod(lambda: next(ids)))
    monkeypatch.setattr(NativeBatchStops, 'new_id', staticmethod(lambda: next(ids)))
    conn = Wire(monkeypatch, 'kucoin', 'api-futures.kucoin.com')
    conn.login()
    return conn


def test_limits(api: Wire) -> None:
    with pytest.raises(SystemExit):
        run(CMD, '')
    with pytest.raises(SystemExit):
        run(CMD + ' --leverage 2.5', '')
    assert run(OPEN + ' --time-in-force fok') == 3
    assert run(OPEN + ' --order 101 2' * 19) == 3
    assert run(OPEN.replace('100 2', '100 2 90 110')) == 3
    assert run(OPEN.replace('100 2', '100 2.5'), '') == 1
    assert not api.calls


def test_batch(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    assert run(F + 'capabilities', '') == 0
    caps = json.loads(capsys.readouterr().out)['venues']['kucoin']
    assert caps['batchTimeInForce'] == ['gtc', 'ioc']
    assert 'fok' in caps['timeInForce']
    cmd = OPEN + ' --time-in-force ioc'
    assert run(cmd, '') == 0
    assert not api.calls
    native = json.loads(capsys.readouterr().out)['nativeOrders']
    assert native[0] == {
        'clientOid': 'a',
        'size': 2,
        'price': '100',
        'leverage': 3,
        'symbol': SYM,
        'type': 'limit',
        'side': 'sell',
        'positionSide': 'SHORT',
        'marginMode': 'CROSS',
        'timeInForce': 'IOC',
        'postOnly': False,
    }
    assert native[1] == native[0] | {'clientOid': 'b', 'size': 1, 'price': '101'}
    api.reply(*PREFLIGHT, good([B, A]))
    assert run(cmd) == 0
    method, url, headers, body = api.calls[-1]
    assert method == 'POST'
    assert url.endswith('/api/v1/orders/multi')
    assert headers['KC-API-SIGN'] == signed(
        (headers['KC-API-TIMESTAMP'] + 'POST/api/v1/orders/multi').encode() + body
    )
    assert json.loads(body) == native
    results = json.loads(capsys.readouterr().out)['results']
    assert [(r['clOrdId'], r['ordId']) for r in results] == [('a', '91'), ('b', '92')]


@pytest.mark.parametrize(
    ('reply', 'expected'),
    [
        (good([FAIL, A]), 5),
        (good([A]), 6),
        (good([A, A]), 6),
        (good([A, B | {'orderId': '91'}]), 6),
        (good([A, B | {'symbol': 'ETHUSDTM'}]), 6),
        (good([A, B | {'clientOid': 'c'}]), 6),
        (good([A, FAIL | {'orderId': '92'}]), 6),
        (good([A, FAIL | {'code': '500000'}]), 6),
        ({'code': '400100'}, 4),
        ({'code': '400100', 'data': [A]}, 6),
        (TimeoutError(), 6),
    ],
)
def test_receipts(
    api: Wire, reply: object, expected: int, capsys: pytest.CaptureFixture[str]
) -> None:
    api.reply(*PREFLIGHT, reply)
    assert run(OPEN) == expected
    result = json.loads(capsys.readouterr().out)
    assert sum(c[0] == 'POST' for c in api.calls) == 1
    if expected == 5:
        assert [r['status'] for r in result['results']] == ['accepted', 'rejected']
    if expected == 6:
        assert '--client-id b' in result['results'][1]['lookup']


def test_net_position(api: Wire) -> None:
    cmd = OPEN + ' --position-mode one-way --post-only'
    for qty in [3, -3]:
        api.reply(
            *map(good, [SPEC, SPEC, {'positionMode': 0}, MARGIN, [POS | {'currentQty': qty}]])
        )
    api.reply(good([A, B]))
    assert run(cmd) == 1
    assert all(c[0] == 'GET' for c in api.calls)
    assert run(cmd) == 0
    assert all(
        i['positionSide'] == 'BOTH' and i['postOnly'] and not i['reduceOnly']
        for i in json.loads(api.calls[-1][3])
    )


STOPS = (
    F
    + 'trade place-batch-algo-orders --symbol XBTUSDTM --unit contract --margin-mode cross --position-side short --trigger-type mark --order tp 92 1 --order sl 104 2 105'
)
HELD = POS | {'positionSide': 'SHORT'}


@pytest.mark.parametrize('net', [False, True])
def test_independent_stops(api: Wire, net: bool, capsys: pytest.CaptureFixture[str]) -> None:
    cmd = STOPS + (' --position-mode one-way' if net else '')
    assert run(cmd, '') == 0
    plan = json.loads(capsys.readouterr().out)
    assert not plan['linked']
    assert not plan['protectionVerified']
    assert not api.calls
    api.reply(
        *map(
            good,
            [SPEC, SPEC, {'positionMode': int(not net)}, MARGIN, [POS if net else HELD], [B, A]],
        )
    )
    assert run(cmd) == 0
    assert api.calls[-1][1].endswith('/api/v1/orders/multi')
    entries = json.loads(api.calls[-1][3])
    assert entries == plan['orders']
    common = {
        'symbol': SYM,
        'side': 'buy',
        'marginMode': 'CROSS',
        'positionSide': 'BOTH' if net else 'SHORT',
        'stopPriceType': 'MP',
    }
    if net:
        common['reduceOnly'] = True
    assert entries == [
        common | {'type': 'market', 'clientOid': 'a', 'stop': 'down', 'stopPrice': '92', 'size': 1},
        common
        | {
            'type': 'limit',
            'clientOid': 'b',
            'stop': 'up',
            'stopPrice': '104',
            'size': 2,
            'price': '105',
            'timeInForce': 'GTC',
        },
    ]
    result = json.loads(capsys.readouterr().out)
    for i, oid in zip(result['results'], ['91', '92'], strict=True):
        assert i['algoId'] == oid
        assert (
            i['lookup'] == f'vt --venue kucoin trade get-algo-order --symbol {SYM} --algo-id {oid}'
        )


@pytest.mark.parametrize(
    ('response', 'code'),
    [(good([FAIL, A]), 5), (good([A]), 6), (TimeoutError(), 6), (good([A, A]), 6)],
)
def test_mixed_stops(
    api: Wire, response: object, code: int, capsys: pytest.CaptureFixture[str]
) -> None:
    api.reply(*PREFLIGHT, good([HELD]), response)
    assert run(STOPS) == code
    assert sum(c[0] == 'POST' for c in api.calls) == 1
    result = json.loads(capsys.readouterr().out)
    if code == 6:
        assert '--algo-client-id b' in result['results'][1]['lookup']


def test_overcommitted(api: Wire) -> None:
    api.reply(*PREFLIGHT, good([HELD | {'currentQty': -2}]))
    assert run(STOPS) == 1
    assert all(c[0] == 'GET' for c in api.calls)


@pytest.mark.parametrize(
    'cmd',
    [
        STOPS.replace('tp 92', 'tp 102'),
        STOPS.replace(' 105', ' 105.01'),
        STOPS.replace('104 2', '104 501'),
    ],
)
def test_stop_tick_or_side(api: Wire, cmd: str) -> None:
    api.reply(good(SPEC), good(SPEC))
    assert run(cmd) == 1
    assert all(c[0] == 'GET' for c in api.calls)


def test_stop_limit(api: Wire) -> None:
    assert run(STOPS + ' --order tp 90 1' * 19) == 3
    assert not api.calls
