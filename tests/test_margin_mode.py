import json

import pytest

from tests.fixtures import bitget as bg
from tests.fixtures import bybit as by
from tests.fixtures import gate as gt
from tests.fixtures import htx as ht
from tests.fixtures import mexc as mx
from tests.fixtures.public import HOSTS, SYMBOLS, public
from tests.helpers import ID, run
from tests.rest_helpers import Wire


WRITABLE = ['bybit', 'gate', 'binance', 'bitget']


def snapshot(venue: str, mode: str) -> list[object]:
    if venue == 'bybit':
        return [
            by.reply({'marginMode': 'ISOLATED_MARGIN' if mode == 'isolated' else 'REGULAR_MARGIN'})
        ]
    if venue == 'gate':
        return [
            gt.ACCOUNT,
            [
                {'mode': k, 'contract': gt.SYMBOL, 'pos_margin_mode': mode}
                for k in ['dual_long', 'dual_short']
            ],
        ]
    if venue == 'binance':
        return [
            [{'symbol': 'BTCUSDT', 'marginType': 'ISOLATED' if mode == 'isolated' else 'CROSSED'}]
        ]
    return [
        bg.reply(
            {'marginCoin': 'USDT', 'marginMode': 'isolated' if mode == 'isolated' else 'crossed'}
        )
    ]


def cmd(venue: str, *, set_mode: bool) -> str:
    command = 'set-margin-mode --margin-mode isolated' if set_mode else 'get-margin-mode'
    suffix = ' --scope account' if set_mode else ''
    if venue != 'bybit':
        suffix = ' --symbol ' + SYMBOLS[venue]
    return f'--venue {venue} account ' + command + suffix


@pytest.mark.parametrize('venue', WRITABLE)
def test_margin(
    venue: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    api = Wire(monkeypatch, venue, HOSTS[venue])
    assert run(cmd(venue, set_mode=True), '') == 0
    preview = json.loads(capsys.readouterr().out)
    assert preview['scope'] == ('account' if venue == 'bybit' else 'symbol')
    assert not api.calls
    api.login()
    api.reply(*snapshot(venue, 'cross'))
    assert run(cmd(venue, set_mode=False), '') == 0
    assert json.loads(capsys.readouterr().out)['data'][0]['marginMode'] == 'cross'


@pytest.mark.parametrize('venue', WRITABLE)
@pytest.mark.parametrize('case', ['changed', 'same', 'timeout', 'stale'])
def test_change(
    venue: str, case: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    api = Wire(monkeypatch, venue, HOSTS[venue]) if venue == 'bybit' else public(monkeypatch, venue)
    api.login()
    api.reply(*snapshot(venue, 'isolated' if case == 'same' else 'cross'))
    ack = {
        'gate': [gt.POS],
        'bybit': by.reply({'reasons': []}),
        'bitget': bg.reply({'symbol': 'BTCUSDT', 'marginCoin': 'USDT', 'marginMode': 'isolated'}),
        'binance': {'code': 200},
    }
    if case == 'timeout':
        api.reply(TimeoutError())
    elif case != 'same':
        api.reply(ack[venue], *snapshot(venue, 'cross' if case == 'stale' else 'isolated'))
    assert run(cmd(venue, set_mode=True)) == (6 if case in ('stale', 'timeout') else 0)
    result = json.loads(capsys.readouterr().out)
    assert result['verified'] == (case in ('same', 'changed'))
    writes = [i for i, c in enumerate(api.calls) if c[0] == 'POST']
    if case == 'same':
        assert not writes
        return
    assert len(writes) == 1
    index = writes[0]
    if venue == 'bybit':
        assert api.body(index) == {'setMarginMode': 'ISOLATED_MARGIN'}
    elif venue == 'gate':
        assert api.body(index) == {'contract': 'ETH_USDT', 'mode': 'ISOLATED'}
        assert api.calls[index][1].endswith('/dual_comp/positions/cross_mode')
    elif venue == 'binance':
        assert api.params(index)['marginType'] == ['ISOLATED']
    else:
        assert api.body(index)['marginMode'] == 'isolated'


def test_okx_per_order(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    api = Wire(monkeypatch, 'okx', HOSTS['okx'])
    assert run(cmd('okx', set_mode=True)) == 3
    capsys.readouterr()
    api.login()
    api.reply({'code': '0', 'data': [{'instId': ID, 'mgnMode': v} for v in ('cross', 'isolated')]})
    assert run(cmd('okx', set_mode=False), '') == 0
    output = json.loads(capsys.readouterr().out)
    assert output['scope'] == 'order'
    assert output['data'][0]['activePositionModes'] == ['cross', 'isolated']
    assert [c[0] for c in api.calls] == ['GET']


@pytest.mark.parametrize('suffix', ['--symbol BTCUSDT', '--scope account --symbol BTCUSDT', ''])
def test_no_scope_expansion(suffix: str, monkeypatch: pytest.MonkeyPatch) -> None:
    api = Wire(monkeypatch, 'bybit', HOSTS['bybit'])
    assert run('--venue bybit account set-margin-mode --margin-mode cross ' + suffix) == 3
    assert not api.calls


@pytest.mark.parametrize('venue', ['htx', 'mexc'])
@pytest.mark.parametrize('case', ['mixed', 'flat', 'empty', 'bad', 'other'])
def test_position_modes(
    venue: str, case: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    htx = venue == 'htx'
    symbol = ht.SYM if htx else mx.SYM
    api = Wire(monkeypatch, venue, 'api.hbdm.com' if htx else 'api.mexc.com')
    prefix = f'--venue {venue} account '
    assert run(prefix + f'set-margin-mode --symbol {symbol} --margin-mode isolated') == 3
    assert not api.calls
    capsys.readouterr()
    initial = dict(ht.POS if htx else mx.POS)
    mode, qty, contract = (
        ('margin_mode', 'volume', 'contract_code') if htx else ('openType', 'holdVol', 'symbol')
    )
    cases = {
        'mixed': [initial, initial | {mode: 'isolated' if htx else 1}],
        'flat': [initial | {qty: 0}],
        'empty': [],
        'bad': [initial | {mode: 'OTHER' if htx else True}],
        'other': [initial | {contract: 'UNKNOWN'}],
    }
    api.login()
    api.reply((ht.v5 if htx else mx.good)(cases[case]))
    code = run(prefix + f'get-margin-mode --symbol {symbol}', '')
    assert len(api.calls) == 1
    assert api.calls[0][0] == 'GET'
    assert api.params(0)[contract] == [symbol]
    if case in ('bad', 'other'):
        assert code != 0
        return
    assert code == 0
    output = json.loads(capsys.readouterr().out)
    assert output['scope'] == 'order'
    assert output['data'] == [
        {
            'selectedPerOrder': True,
            'marginMode': None,
            'activePositionModes': ['cross', 'isolated'] if case == 'mixed' else [],
        }
    ]
