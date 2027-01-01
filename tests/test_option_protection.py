"""Whole-position market protection requires explicit scope."""

import json

import pytest

from votli.products.derivatives.orders import Orders

from tests.fixtures import options as o
from tests.helpers import run
from tests.rest_helpers import Wire


ENTRY = o.order('bybit').replace('limit --price 5000', 'market')
SCOPE = ' --protect-full-position'
MARK = o.by({'symbol': o.BY, 'markPrice': '5000', 'lastPrice': '6100'})


@pytest.fixture
def bybit(monkeypatch: pytest.MonkeyPatch) -> Wire:
    api = Wire(monkeypatch, 'bybit', o.HOSTS['bybit'])
    monkeypatch.setattr(Orders, 'new_id', staticmethod(lambda: o.SID))
    api.login()
    return api


@pytest.mark.parametrize(
    'levels',
    [{'takeProfit': '6000'}, {'stopLoss': '4000'}, {'takeProfit': '6000', 'stopLoss': '4000'}],
)
def test_native_scope(
    bybit: Wire, levels: dict[str, str], capsys: pytest.CaptureFixture[str]
) -> None:
    cmd = (
        ENTRY
        + SCOPE
        + ''.join((' --tp ' if k == 'takeProfit' else ' --sl ') + v for k, v in levels.items())
    )
    assert run(cmd, '') == 0
    preview = json.loads(capsys.readouterr().out)
    assert preview['protectionScope'] == 'position'
    assert preview['triggerBasis'] == 'mark'
    assert 'entire' in preview['warning']
    assert not bybit.calls
    o.spec(bybit)
    bybit.reply(MARK, o.KEY, o.by(), MARK, o.ack(bybit))
    assert run(cmd) == 0
    result = json.loads(capsys.readouterr().out)
    assert result['protectionVerified'] is False
    assert result['protectionScope'] == 'position'
    assert result['attachedToOrder'] is True
    assert sum(method == 'POST' for method, *_ in bybit.calls) == 1
    assert bybit.body() == preview['nativeOrder']
    assert bybit.body() == {
        'category': 'option',
        'symbol': o.BY,
        'orderLinkId': o.SID,
        'side': 'Buy',
        'orderType': 'Market',
        'qty': '0.01',
        'reduceOnly': False,
        **levels,
    }


def test_no_implicit_full_position(bybit: Wire) -> None:
    for cmd in [
        ENTRY + ' --sl 4000',
        o.order('bybit') + SCOPE + ' --sl 4000',
        ENTRY + SCOPE + ' --sl 4000 --sl-type last',
        ENTRY + SCOPE + ' --sl 4000 --sl-limit 3995',
        o.order('okx') + SCOPE + ' --tp 0.2',
    ]:
        assert run(cmd) == 3
    assert not bybit.calls


@pytest.mark.parametrize('level', ['5000', '6000', '4001'])
def test_bybit_option_mark(bybit: Wire, level: str) -> None:
    o.spec(bybit)
    if level != '4001':
        bybit.reply(MARK)
    assert run(ENTRY + SCOPE + ' --sl ' + level, '--check') == 1
    assert not bybit.queue


def test_existing_protection(bybit: Wire) -> None:
    o.spec(bybit)
    bybit.reply(MARK, o.KEY, o.by(o.position('bybit') | {'takeProfit': '5800', 'stopLoss': '0'}))
    assert run(ENTRY + SCOPE + ' --tp 6000') == 1
    assert not bybit.queue
    assert all(m == 'GET' for m, *_ in bybit.calls)


def test_mark_changed_or_protection_unknown(bybit: Wire) -> None:
    o.spec(bybit)
    bybit.reply(MARK, o.KEY, o.by(o.position('bybit')))
    assert run(ENTRY + SCOPE + ' --tp 6000') == 1
    o.spec(bybit)
    bybit.reply(
        MARK,
        o.KEY,
        o.by(o.position('bybit') | {'takeProfit': '0.0000', 'stopLoss': ''}),
        o.by({'symbol': o.BY, 'markPrice': '6200'}),
    )
    assert run(ENTRY + SCOPE + ' --tp 6000') == 1
    assert not bybit.queue
    assert all(m == 'GET' for m, *_ in bybit.calls)
