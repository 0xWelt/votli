"""Distinguish configured leverage from observations on isolated positions."""

import json

import pytest

from tests.fixtures.kucoin import MARGIN, MODE, POS, SPEC, SYM, F, good
from tests.helpers import run
from tests.rest_helpers import Wire


GET = F + 'account get-leverage --symbol XBTUSDTM --margin-mode '
MULTIPLE = {'symbol': SYM, 'leverage': '3.0'}
ISOLATED = {'symbol': SYM, 'marginMode': 'ISOLATED'}
NET = {'positionMode': 0}
SHORT = POS | {
    'crossMode': False,
    'marginMode': 'ISOLATED',
    'leverage': '5',
    'realLeverage': '3.12',
    'positionSide': 'SHORT',
}
LONG = SHORT | {'positionSide': 'LONG', 'currentQty': 10, 'leverage': '2.6'}


@pytest.fixture
def api(monkeypatch: pytest.MonkeyPatch) -> Wire:
    conn = Wire(monkeypatch, 'kucoin', 'api-futures.kucoin.com')
    conn.login()
    return conn


def test_cross(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    api.reply(*map(good, [MODE, MARGIN, MULTIPLE]))
    assert run(GET + 'cross', '') == 0
    assert api.calls[-1][1].endswith('/api/v2/getCrossUserLeverage?symbol=XBTUSDTM')
    data = json.loads(capsys.readouterr().out)['data'][0]
    assert data == {
        'marginMode': 'cross',
        'positionMode': 'hedge',
        'leverageSource': 'symbol_setting',
        'long': '3',
        'short': '3',
    }


@pytest.mark.parametrize(
    ('mode', 'positions', 'long', 'short'),
    [
        (MODE, [], None, None),
        (MODE, [SHORT], None, '5'),
        (MODE, [LONG, SHORT], '2.6', '5'),
        (NET, [SHORT | {'positionSide': 'BOTH'}], None, '5'),
        (NET, [LONG | {'positionSide': 'BOTH'}], '2.6', None),
        (MODE, [SHORT | {'isOpen': False, 'currentQty': 0}], None, None),
    ],
)
def test_observed(
    api: Wire,
    mode: object,
    positions: object,
    long: str | None,
    short: str | None,
    capsys: pytest.CaptureFixture[str],
) -> None:
    api.reply(*map(good, [mode, ISOLATED, positions]))
    assert run(GET + 'isolated', '') == 0
    data = json.loads(capsys.readouterr().out)['data'][0]
    assert data['leverageSource'] == 'open_position'
    assert (data['long'], data['short']) == (long, short)
    assert 'realLeverage' not in data
    assert api.calls[-1][1].endswith('/api/v2/position?symbol=XBTUSDTM')


@pytest.mark.parametrize(
    ('kind', 'replies'),
    [
        ('cross', [MODE, ISOLATED]),
        ('cross', [MODE, MARGIN, MULTIPLE | {'symbol': 'OTHER'}]),
        ('cross', [MODE, MARGIN, MULTIPLE | {'leverage': 0}]),
        ('isolated', [MODE, ISOLATED, [SHORT, SHORT]]),
        ('isolated', [NET, ISOLATED, [LONG]]),
        ('isolated', [MODE, ISOLATED, [LONG | {'leverage': None}]]),
        ('isolated', [MODE, ISOLATED, [LONG | {'isOpen': False}]]),
        ('isolated', [MODE, ISOLATED, [LONG | {'crossMode': True}]]),
    ],
)
def test_conflicting_evidence(api: Wire, kind: str, replies: list[object]) -> None:
    api.reply(*map(good, replies))
    assert run(GET + kind, '') == 1
    assert all(c[0] == 'GET' for c in api.calls)


SET_MODE = F + 'account set-margin-mode --symbol XBTUSDTM --margin-mode isolated'
SET_LEVEL = F + 'account set-leverage --symbol XBTUSDTM --margin-mode cross --leverage 6'
NEW = MULTIPLE | {'leverage': '6'}


def test_setting_scope(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    assert run(F + 'capabilities', '') == 0
    assert json.loads(capsys.readouterr().out)['venues']['kucoin']['leverageWriteModes'] == [
        'cross'
    ]
    assert run(SET_MODE, '') == 0
    assert json.loads(capsys.readouterr().out)['scope'] == 'symbol'
    assert run(SET_LEVEL, '') == 0
    assert json.loads(capsys.readouterr().out)['positionSide'] == 'both'
    assert run(SET_MODE + ' --scope account') == 3
    assert run(SET_LEVEL.replace('cross', 'isolated')) == 3
    assert run(SET_LEVEL + ' --position-side long') == 3
    assert not api.calls


@pytest.mark.parametrize(
    'case', ['changed', 'unchanged', 'rejected', 'stale', 'timeout', 'bad_echo', 'read_error']
)
@pytest.mark.parametrize('level', [True, False])
def test_setting(api: Wire, case: str, level: bool, capsys: pytest.CaptureFixture[str]) -> None:
    current = [MODE, MARGIN, MULTIPLE] if level else [MARGIN]
    new = [MODE, MARGIN, NEW] if level else [ISOLATED]
    ack = good(True if level else ISOLATED)
    params = {'symbol': SYM, 'leverage': '6'} if level else ISOLATED
    route = '/api/v2/changeCrossUserLeverage' if level else '/api/v2/position/changeMarginMode'
    api.reply(good(SPEC), *map(good, new if case == 'unchanged' else current))
    if case != 'unchanged':
        api.reply(
            {
                'timeout': TimeoutError(),
                'bad_echo': good(1 if level else MARGIN),
                'rejected': {'code': '400100'},
            }.get(case, ack)
        )
        if case == 'read_error':
            api.reply(TimeoutError())
        elif case in ('stale', 'changed'):
            api.reply(*map(good, new if case == 'changed' else current))
    success = case in ('changed', 'unchanged')
    assert run(SET_LEVEL if level else SET_MODE) == (
        0 if success else 4 if case == 'rejected' else 6
    )
    out = json.loads(capsys.readouterr().out)
    assert out['verified'] is success
    assert not api.queue
    writes = [i for i, c in enumerate(api.calls) if c[0] == 'POST']
    if case == 'unchanged':
        assert not writes
    else:
        assert len(writes) == 1
        assert api.calls[writes[0]][1].endswith(route)
        assert api.body(writes[0]) == params


def test_no_automatic_switch(api: Wire) -> None:
    api.reply(*map(good, [SPEC, MODE, ISOLATED]))
    assert run(SET_LEVEL) == 1
    assert all(c[0] == 'GET' for c in api.calls)


def test_set_leverage_help(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as done:
        run(F + 'account set-leverage --help', '')
    assert done.value.code == 0
    help_text = capsys.readouterr().out
    assert '--margin-mode <cross>' in help_text
    assert '--position-side <both>' in help_text
    assert 'isolated' not in help_text
