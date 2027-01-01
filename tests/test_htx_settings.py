"""HTX position settings with shared or directional scope."""

import json

import pytest

from tests.fixtures.htx import MODE, NET, POS, SPEC, SYM, P, ok, v5
from tests.helpers import run
from tests.rest_helpers import Wire


LEVEL = P + 'account set-leverage --symbol BTC-USDT --leverage 5 --margin-mode '
CROSS = LEVEL + 'cross'
SIDE = LEVEL + 'isolated --position-side short'
MARGIN = (
    P
    + 'account adjust-isolated-margin --symbol BTC-USDT --position-side long --amount 2.5 --direction '
)
HELD = POS | {
    'margin_mode': 'isolated',
    'position_side': 'long',
    'margin_currency': 'USDT',
    'margin': '12.5',
}


def level(side: str, value: int, mode: str = 'cross') -> dict[str, object]:
    return {
        'contract_code': SYM,
        'position_side': side,
        'margin_mode': mode,
        'lever_rate': value,
        'available_lever': [3, 4, 5],
    }


@pytest.fixture
def api(monkeypatch: pytest.MonkeyPatch) -> Wire:
    conn = Wire(monkeypatch, 'htx', 'api.hbdm.com')
    conn.login()
    return conn


def test_scope(api: Wire) -> None:
    for cmd in (CROSS, SIDE, MARGIN + 'add'):
        assert run(cmd, '') == 0
    assert run(LEVEL + 'isolated') == 3
    assert run(CROSS + ' --position-side long') == 3
    assert run(SIDE + ' --position-mode one-way') == 3
    assert run(CROSS.replace('5', '2.5')) == 1
    assert not api.calls


@pytest.mark.parametrize(
    ('net', 'margin'), [(True, 'isolated'), (False, 'cross'), (False, 'isolated'), (True, 'cross')]
)
def test_leverage(api: Wire, net: bool, margin: str, capsys: pytest.CaptureFixture[str]) -> None:
    directional = margin == 'isolated' and not net
    side = 'both' if net else 'short'
    mode = v5(NET if net else MODE)
    others = [level('long', 4, margin)] if directional else []
    before = level(side, 3, margin)
    updated = level(side, 5, margin)
    api.reply(ok([SPEC]), mode, v5([before, *others]), v5(updated), mode, v5([*others, updated]))
    command = SIDE if directional else LEVEL + margin
    assert run(command + (' --position-mode one-way' if net else '')) == 0
    assert api.body(3) == {'contract_code': SYM, 'margin_mode': margin, 'lever_rate': '5'} | (
        {'position_side': 'short'} if directional else {}
    )
    assert '/v5/position/lever?' in api.calls[3][1]
    result = json.loads(capsys.readouterr().out)
    assert result['verified']
    assert result['current']['short'] == '5'
    assert result['current']['long'] == ('4' if directional else '5')


BASE = level('long', 3)
CHANGED = level('long', 5)


@pytest.mark.parametrize(
    ('replies', 'code'),
    [
        ([v5([CHANGED])], 0),
        ([v5([BASE | {'available_lever': [3, 4]}])], 1),
        ([v5([BASE, level('short', 4)])], 1),
        ([v5([BASE, BASE])], 1),
        ([v5([BASE]), TimeoutError()], 6),
        ([v5([BASE]), v5(CHANGED | {'contract_code': 'ETH-USDT'})], 6),
        ([v5([BASE]), v5(CHANGED), v5(MODE), v5([BASE])], 6),
        ([v5([BASE]), v5(CHANGED), v5(NET), v5([level('both', 5)])], 6),
    ],
)
def test_limit_or_mismatch(api: Wire, replies: list[object], code: int) -> None:
    api.reply(ok([SPEC]), v5(MODE), *replies)
    assert run(CROSS) == code
    assert sum(c[0] == 'POST' for c in api.calls) == int(code == 6)


@pytest.mark.parametrize(
    ('net', 'direction', 'amount'), [(True, 'add', '15'), (False, 'reduce', '10')]
)
def test_adjust(api: Wire, net: bool, direction: str, amount: str) -> None:
    side = 'both' if net else 'long'
    pos = HELD | {'position_side': side}
    mode = v5(NET if net else MODE)
    api.reply(ok([SPEC]), mode, v5([pos]), v5(None), mode, v5([pos | {'margin': amount}]))
    assert run(MARGIN + direction + (' --position-mode one-way' if net else '')) == 0
    assert api.body(3) == {
        'contract_code': SYM,
        'position_side': side,
        'amount': '2.5',
        'type': direction,
    }
    assert '/v5/position/margin?' in api.calls[3][1]


@pytest.mark.parametrize(
    ('replies', 'code'),
    [
        ([v5([])], 1),
        ([v5([HELD | {'margin_mode': 'cross'}])], 1),
        ([v5([HELD | {'direction': 'sell'}])], 1),
        ([v5([HELD | {'margin_currency': 'BTC'}])], 1),
        ([v5([HELD]), TimeoutError()], 6),
        ([v5([HELD]), {'code': 200}], 6),
        ([v5([HELD]), v5(None), v5(MODE), v5([HELD])], 6),
        ([v5([HELD]), v5(None), v5(MODE), v5([HELD | {'margin': '15', 'volume': '1'}])], 6),
    ],
)
def test_collateral_mismatch(api: Wire, replies: list[object], code: int) -> None:
    api.reply(ok([SPEC]), v5(MODE), *replies)
    assert run(MARGIN + 'add') == code
    assert sum(c[0] == 'POST' for c in api.calls) == int(code == 6)
