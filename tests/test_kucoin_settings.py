"""Distinguish configured leverage from observations on isolated positions."""

import json

import pytest

from tests.helpers import run
from tests.rest_helpers import Wire
from tests.test_kucoin import MARGIN, MODE, POS, SYM, F, good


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
