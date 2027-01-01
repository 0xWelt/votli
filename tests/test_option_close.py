"""A full option close cannot be emulated with the observed quantity."""

import json
from types import SimpleNamespace

import pytest

from tests.fixtures import options as o
from tests.helpers import run
from tests.rest_helpers import Wire


CLOSE = (
    o.prefix('gate')
    + f'trade close-position --symbol {o.GA} --position-mode one-way --position-side short --margin-mode native'
)
SHORT = o.position('gate', '-5')
TAG = 't-' + 'a' * 24
ACK = o.TRADES['gate'] | {'is_close': True, 'status': 'finished', 'text': TAG, 'size': 0}


@pytest.fixture
def gate(monkeypatch: pytest.MonkeyPatch) -> Wire:
    monkeypatch.setattr(
        'votli.products.derivatives.close.uuid4', lambda: SimpleNamespace(hex='a' * 32)
    )
    api = Wire(monkeypatch, 'gate', o.HOSTS['gate'])
    api.login()
    return api


@pytest.mark.parametrize(
    'case', ['ok', 'timeout', 'side', 'partial', 'no-flag', 'different', 'wrong-text']
)
def test_native_close(gate: Wire, case: str, capsys: pytest.CaptureFixture[str]) -> None:
    assert run(CLOSE, '') == 0
    preview = json.loads(capsys.readouterr().out)
    assert not gate.calls
    assert preview['order'] == {
        'contract': o.GA,
        'size': 0,
        'tif': 'ioc',
        'price': '0',
        'text': TAG,
        'close': True,
    }
    o.spec(gate)
    gate.reply({'currency': 'USDT'}, [SHORT])
    if case == 'timeout':
        gate.reply(TimeoutError())
    elif case in ('ok', 'partial', 'side'):
        gate.reply(
            ACK, [] if case == 'ok' else [o.position('gate', '-2' if case == 'partial' else '1')]
        )
    else:
        gate.reply(
            ACK
            | {
                'text': 't-other' if case == 'wrong-text' else TAG,
                'contract': o.GA[:-1] + 'P' if case == 'different' else o.GA,
                'is_close': case != 'no-flag',
            }
        )
    assert run(CLOSE) == (0 if case == 'ok' else 6)
    assert sum(method == 'POST' for method, *_ in gate.calls) == 1
    assert not gate.queue
    assert gate.calls[3][1].endswith('/options/orders')
    assert gate.body(3) == preview['order']
    result = json.loads(capsys.readouterr().out)
    assert '--client-id' not in result['orderLookup']
    if case == 'ok':
        assert result['positionFlat'] is True
        assert result['orderLookup'].endswith('--order-id 12')
    elif case == 'timeout':
        assert '--product option trade get-fills' in result['fillsLookup']


def test_close_scope(gate: Wire) -> None:
    assert run(CLOSE.replace('native', 'cross')) == 3
    assert run(CLOSE.replace('one-way', 'hedge')) == 3
    assert not gate.calls
    for position, code in [([], 0), ([o.position('gate')], 1), ([SHORT, SHORT], 1)]:
        o.spec(gate)
        gate.reply({'currency': 'USDT'}, position)
        assert run(CLOSE) == code
        assert not gate.queue
    assert all(m == 'GET' for m, *_ in gate.calls)
