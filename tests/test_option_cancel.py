"""Cancellation must never expand beyond the selected option and order family."""

import json

import pytest

from tests import test_options as o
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
