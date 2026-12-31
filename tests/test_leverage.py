import json

import pytest

from votli import VENUES

from tests import test_bitget as bg
from tests import test_bybit as by
from tests import test_gate as gt
from tests.helpers import ID, run
from tests.public import HOSTS, SYMBOLS, public
from tests.rest_helpers import Wire


def command(venue: str, *, write: bool = True) -> str:
    mode = 'isolated' if venue in ('okx', 'bybit', 'bitget') else 'cross'
    op = 'set-leverage' if write else 'get-leverage'
    cmd = f'--venue {venue} account {op} --symbol {SYMBOLS[venue]} --margin-mode {mode}'
    if write:
        cmd += ' --leverage 4'
        if mode == 'isolated':
            cmd += ' --position-side long'
    return cmd


def snapshot(venue: str, lev: str = '3') -> list[object]:
    if venue == 'okx':
        return [
            {'code': '0', 'data': [{'posMode': 'long_short_mode'}]},
            {
                'code': '0',
                'data': [
                    {'instId': ID, 'mgnMode': 'isolated', 'posSide': side, 'lever': v}
                    for side, v in [('long', lev), ('short', '2')]
                ],
            },
        ]
    if venue == 'binance':
        return [
            {'dualSidePosition': True},
            [{'symbol': 'BTCUSDT', 'marginType': 'CROSSED', 'leverage': int(lev)}],
        ]
    if venue == 'gate':
        return [
            gt.ACCOUNT,
            [
                gt.POS | {'mode': side, 'cross_leverage_limit': lev}
                for side in ('dual_long', 'dual_short')
            ],
        ]
    if venue == 'bybit':
        return [
            by.reply({'marginMode': 'ISOLATED_MARGIN'}),
            by.page(
                {'symbol': 'BTCUSDT', 'positionIdx': 1, 'leverage': lev},
                {'symbol': 'BTCUSDT', 'positionIdx': 2, 'leverage': '2'},
            ),
        ]
    return [
        bg.reply(
            bg.ACCOUNT
            | {'marginMode': 'isolated', 'isolatedLongLever': lev, 'isolatedShortLever': '2'}
        )
    ]


ACK = {
    'okx': {
        'code': '0',
        'data': [{'instId': ID, 'mgnMode': 'isolated', 'posSide': 'long', 'lever': '4'}],
    },
    'binance': {'symbol': 'BTCUSDT', 'leverage': 4},
    'bybit': by.reply({}),
    'bitget': bg.reply({'symbol': 'BTCUSDT', 'marginCoin': 'USDT'}),
    'gate': [gt.POS],
}


@pytest.mark.parametrize('venue', list(VENUES))
def test_get_and_offline_preview(
    venue: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    api = Wire(monkeypatch, venue, HOSTS[venue])
    assert run(command(venue), '') == 0
    assert json.loads(capsys.readouterr().out)['status'] == 'preview'
    assert not api.calls
    api.login()
    api.reply(*snapshot(venue))
    assert run(command(venue, write=False), '') == 0
    assert json.loads(capsys.readouterr().out)['data'][0]['long'] == '3'
    assert all(i[0] == 'GET' for i in api.calls)


@pytest.mark.parametrize('venue', list(VENUES))
def test_single_verified_write(
    venue: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    api = public(monkeypatch, venue)
    api.login()
    api.reply(*snapshot(venue), ACK[venue], *snapshot(venue, '4'))
    assert run(command(venue)) == 0
    data = json.loads(capsys.readouterr().out)
    assert data['status'] == 'accepted'
    assert data['verified']
    assert data['current']['long'] == '4'
    posts = [i for i, c in enumerate(api.calls) if c[0] != 'GET']
    assert len(posts) == 1
    index = posts[0]
    assert index < len(api.calls) - 1
    assert api.calls[index][0] == 'POST'
    if venue == 'gate':
        assert api.params(index) == {'leverage': ['4'], 'margin_mode': ['cross']}
        assert '/set_leverage?' in api.calls[index][1]
    elif venue == 'binance':
        assert api.params(index)['leverage'] == ['4']
    elif venue == 'okx':
        assert api.body(index) == {
            'instId': ID,
            'mgnMode': 'isolated',
            'lever': '4',
            'posSide': 'long',
        }
    else:
        a, b = (
            ('buyLeverage', 'sellLeverage')
            if venue == 'bybit'
            else ('longLeverage', 'shortLeverage')
        )
        assert (api.body(index)[a], api.body(index)[b]) == ('4', '2')


@pytest.mark.parametrize('venue', list(VENUES))
@pytest.mark.parametrize('case', ['unchanged', 'timeout', 'stale', 'mode'])
def test_no_replay(
    venue: str, case: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    api = public(monkeypatch, venue)
    api.login()
    api.reply(*snapshot(venue, '4' if case == 'unchanged' else '3'))
    cmd = command(venue)
    if case == 'mode':
        cmd += ' --position-mode one-way'
        if '--position-side long' in cmd:
            cmd = cmd.replace('--position-side long', '')
    if case == 'timeout':
        api.reply(TimeoutError())
    if case == 'stale':
        api.reply(ACK[venue], *snapshot(venue))
    code = run(cmd)
    data = json.loads(capsys.readouterr().out)
    if case in ('stale', 'timeout'):
        assert code == 6
        assert data['verified'] is False
        assert 'get-leverage' in data['lookup']
        assert len([c for c in api.calls if c[0] == 'POST']) == 1
    else:
        assert (code == 0 and data['status'] == 'unchanged') if case == 'unchanged' else code != 0
        assert all(c[0] == 'GET' for c in api.calls)


@pytest.mark.parametrize('venue', list(VENUES))
def test_no_side_leverage_in_cross(venue: str) -> None:
    assert (
        run(
            f'--venue {venue} account set-leverage --symbol {SYMBOLS[venue]} --margin-mode cross --position-side short --leverage 5',
            '',
        )
        == 3
    )
