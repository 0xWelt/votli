"""Cancellation must never expand beyond the selected option and order family."""

import json

import pytest

from tests.fixtures import options as o
from tests.helpers import run
from tests.rest_helpers import Wire


def cancel(v: str) -> str:
    return (
        o.prefix(v) + 'trade cancel-all-orders --symbol ' + o.SYMBOLS[v] + ' --order-kind ordinary'
    )


@pytest.fixture
def bybit(monkeypatch: pytest.MonkeyPatch) -> Wire:
    api = Wire(monkeypatch, 'bybit', o.HOSTS['bybit'])
    api.login()
    return api


ORDER = o.TRADES['bybit']
BY = cancel('bybit')


@pytest.mark.parametrize(
    'case', ['accepted', 'unexpected', 'remaining', 'timeout', 'wrong-category', 'empty']
)
def test_bybit_option_cancel(bybit: Wire, case: str, capsys: pytest.CaptureFixture[str]) -> None:
    assert run(BY, '') == 0
    assert '--ordinary-only' in json.loads(capsys.readouterr().out)['lookup']
    assert not bybit.calls
    o.spec(bybit)
    bybit.reply(o.KEY)
    if case == 'empty':
        bybit.reply(o.by())
        assert run(BY) == 0
        assert all(m == 'GET' for m, *_ in bybit.calls)
        return
    bybit.reply(
        o.reply({'category': 'option', 'list': [ORDER], 'nextPageCursor': 'a%2Bb'}),
        o.by(ORDER | {'orderId': '13'}),
    )
    result: dict[str, object] = {
        'success': '1',
        'category': 'linear' if case == 'wrong-category' else 'option',
        'list': [{'orderId': '12'}, {'orderId': '14' if case == 'unexpected' else '13'}],
    }
    bybit.reply(TimeoutError() if case == 'timeout' else o.reply(result))
    if case in ('accepted', 'remaining'):
        bybit.reply(o.by() if case == 'accepted' else o.by(ORDER))
    assert run(BY) == (0 if case == 'accepted' else 6)
    assert not bybit.queue
    assert bybit.params(3)['cursor'] == ['a+b']
    writes = [c for c in bybit.calls if c[0] == 'POST']
    assert len(writes) == 1
    assert writes[0][1].endswith('/v5/order/cancel-all')
    assert json.loads(writes[0][3]) == {
        'category': 'option',
        'symbol': o.BY,
        'orderFilter': 'Order',
    }
    assert all(
        'orderFilter=Order' in url and o.BY in url
        for method, url, *_ in bybit.calls
        if method == 'GET' and 'order/realtime' in url
    )


@pytest.mark.parametrize(
    'changes',
    [
        {'symbol': o.BY.replace('-C-', '-P-')},
        {'stopOrderType': 'TakeProfit'},
        {'orderStatus': 'Filled'},
        {'category': 'inverse'},
    ],
)
def test_bybit_cancel_family(bybit: Wire, changes: dict[str, str]) -> None:
    for kind in ['all', 'algo']:
        assert run(BY.replace('ordinary', kind)) == 3
    assert not bybit.calls
    o.spec(bybit)
    bybit.reply(o.KEY, o.by(ORDER | changes))
    assert run(BY) == 1
    assert all(m == 'GET' for m, *_ in bybit.calls)


BN = o.TRADES['binance']
BINANCE = cancel('binance')


@pytest.fixture
def binance(monkeypatch: pytest.MonkeyPatch) -> Wire:
    api = Wire(monkeypatch, 'binance', o.HOSTS['binance'])
    api.login()
    return api


@pytest.mark.parametrize(
    'case', ['accepted', 'wrong-symbol', 'remaining', 'timeout', 'no-code', 'empty']
)
def test_eapi_cancel_all(binance: Wire, case: str, capsys: pytest.CaptureFixture[str]) -> None:
    o.spec(binance)
    if case == 'empty':
        binance.reply([])
        assert run(BINANCE) == 0
        assert all(m == 'GET' for m, *_ in binance.calls)
        return
    reply: dict[str, str] = {'code': '0', 'msg': 'success'}
    if case == 'wrong-symbol':
        reply['symbol'] = o.BN[:-1] + 'P'
    if case == 'no-code':
        del reply['code']
    binance.reply([BN], TimeoutError() if case == 'timeout' else reply)
    if case in ('accepted', 'remaining'):
        binance.reply([BN] if case == 'remaining' else [])
    assert run(BINANCE) == (0 if case == 'accepted' else 6)
    result = json.loads(capsys.readouterr().out)
    assert '--product option' in result['lookup']
    assert sum(m == 'DELETE' for m, *_ in binance.calls) == 1
    assert '/eapi/v1/allOpenOrders?' in binance.calls[2][1]
    for idx in range(1, len(binance.calls)):
        assert binance.params(idx)['symbol'] == [o.BN]
        assert not {'limit', 'underlying'} & binance.params(idx).keys()
    assert not binance.queue


def test_eapi_open_orders(binance: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    assert run(BINANCE.replace('ordinary', 'algo')) == 3
    assert not binance.calls
    capsys.readouterr()
    binance.reply([BN, BN | {'orderId': 13}])
    assert (
        run(
            o.prefix('binance')
            + 'trade get-open-orders --ordinary-only --symbol '
            + o.BN
            + ' --limit 1',
            '',
        )
        == 0
    )
    report = json.loads(capsys.readouterr().out)
    assert len(report['data']) == 1
    assert report['possiblyTruncated']
    assert 'limit' not in binance.params()
    o.spec(binance)
    binance.reply([BN | {'optionSide': 'PUT'}])
    assert run(BINANCE) == 1
    assert all(m == 'GET' for m, *_ in binance.calls)


GATE = cancel('gate')
GA = o.TRADES['gate']


@pytest.mark.parametrize(
    'case', ['accepted', 'missing', 'remaining', 'other', 'timeout', 'filled', 'bad-scope']
)
def test_gate_option_cancel(monkeypatch: pytest.MonkeyPatch, case: str) -> None:
    gate = Wire(monkeypatch, 'gate', o.HOSTS['gate'])
    gate.login()
    assert run(GATE.replace('ordinary', 'all')) == 3
    assert not gate.calls
    o.spec(gate)
    gate.reply([GA | {'contract': o.GA[:-1] + 'P' if case == 'bad-scope' else o.GA}])
    if case == 'bad-scope':
        assert run(GATE) == 1
        assert all(m == 'GET' for m, *_ in gate.calls)
        return
    reply = GA | {
        'contract': o.GA[:-1] + 'P' if case == 'other' else o.GA,
        'status': 'finished',
        'finish_as': 'filled' if case == 'filled' else 'cancelled',
    }
    gate.reply(TimeoutError() if case == 'timeout' else [] if case == 'missing' else [reply])
    if case in ('accepted', 'remaining'):
        gate.reply([GA] if case == 'remaining' else [])
    assert run(GATE) == (0 if case == 'accepted' else 6)
    assert not gate.queue
    assert sum(m == 'DELETE' for m, *_ in gate.calls) == 1
    assert '/api/v4/options/orders?' in gate.calls[2][1]
    assert gate.params(2) == {'contract': [o.GA]}
