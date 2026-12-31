import json

import pytest

from tests import test_bitget as bg
from tests import test_bybit as by
from tests.helpers import run
from tests.public import HOSTS, public
from tests.rest_helpers import Wire


SCOPES = {
    'okx': 'account',
    'binance': 'account',
    'bybit': 'symbol',
    'bitget': 'product',
    'gate': 'product',
}


def snapshot(venue: str, *, hedge: bool) -> object:
    return {
        'okx': {'code': '0', 'data': [{'posMode': 'long_short_mode' if hedge else 'net_mode'}]},
        'binance': {'dualSidePosition': hedge},
        'bybit': by.page(
            {'symbol': 'BTCUSDT', 'positionIdx': 1}, {'symbol': 'BTCUSDT', 'positionIdx': 2}
        )
        if hedge
        else by.page({'symbol': 'BTCUSDT', 'positionIdx': 0}),
        'bitget': bg.reply(
            {'marginCoin': 'USDT', 'posMode': 'hedge_mode' if hedge else 'one_way_mode'}
        ),
        'gate': {'currency': 'USDT', 'position_mode': 'dual' if hedge else 'single'},
    }[venue]


def command(venue: str, *, write: bool = True) -> str:
    op = (
        f'set-position-mode --position-mode one-way --scope {SCOPES[venue]}'
        if write
        else 'get-position-mode'
    )
    symbol = ' --symbol BTCUSDT' if venue in ('bybit', 'bitget') else ''
    return f'--venue {venue} account {op}{symbol}'


@pytest.mark.parametrize('venue', list(SCOPES))
def test_preview_and_read(
    venue: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    api = Wire(monkeypatch, venue, HOSTS[venue])
    assert run(command(venue), '') == 0
    preview = json.loads(capsys.readouterr().out)
    assert preview['scope'] == SCOPES[venue]
    assert preview['lookup'] == 'vt ' + command(venue, write=False)
    if venue == 'bitget':
        assert 'symbol' not in preview
        assert preview['lookupSymbol'] == 'BTCUSDT'
    if venue == 'binance':
        assert 'COIN-M' in preview['warning']
    assert not api.calls
    api.login()
    api.reply(snapshot(venue, hedge=True))
    assert run(command(venue, write=False), '') == 0
    assert json.loads(capsys.readouterr().out)['data'][0] == {'positionMode': 'hedge'}


@pytest.mark.parametrize('venue', list(SCOPES))
@pytest.mark.parametrize('case', ['changed', 'same', 'stale', 'timeout'])
def test_switch(
    venue: str, case: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    api = (
        public(monkeypatch, venue)
        if venue in ('bybit', 'bitget')
        else Wire(monkeypatch, venue, HOSTS[venue])
    )
    api.login()
    ack = {
        'okx': snapshot('okx', hedge=False),
        'binance': {'code': 200},
        'bitget': bg.reply({'posMode': 'one_way_mode'}),
        'gate': snapshot('gate', hedge=False),
        'bybit': by.reply({}),
    }
    api.reply(snapshot(venue, hedge=case != 'same'))
    if case == 'timeout':
        api.reply(TimeoutError())
    elif case != 'same':
        api.reply(ack[venue], snapshot(venue, hedge=case == 'stale'))
    assert run(command(venue)) == (6 if case in ('stale', 'timeout') else 0)
    data = json.loads(capsys.readouterr().out)
    assert data['verified'] == (case in ('same', 'changed'))
    writes = [i for i, c in enumerate(api.calls) if c[0] != 'GET']
    if case == 'same':
        assert data['status'] == 'unchanged'
        assert not writes
        return
    assert len(writes) == 1
    index = writes[0]
    assert api.calls[index][0] == 'POST'
    if venue == 'binance':
        assert api.params(index)['dualSidePosition'] == ['false']
    elif venue == 'gate':
        assert api.params(index) == {'position_mode': ['single']}
    else:
        assert (
            api.body(index)
            == {
                'okx': {'posMode': 'net_mode'},
                'bitget': {'productType': 'USDT-FUTURES', 'posMode': 'one_way_mode'},
                'bybit': {'category': 'linear', 'symbol': 'BTCUSDT', 'mode': 0},
            }[venue]
        )


@pytest.mark.parametrize('venue', list(SCOPES))
def test_wrong_scope(venue: str, monkeypatch: pytest.MonkeyPatch) -> None:
    api = Wire(monkeypatch, venue, HOSTS[venue])
    wrong = 'symbol' if SCOPES[venue] != 'symbol' else 'account'
    assert run(command(venue).replace('--scope ' + SCOPES[venue], '--scope ' + wrong)) == 3
    assert not api.calls


def test_open_orders_block_change(monkeypatch: pytest.MonkeyPatch) -> None:
    api = Wire(monkeypatch, 'binance', HOSTS['binance'])
    api.login()
    api.reply(snapshot('binance', hedge=True), {'code': -4067})
    assert run(command('binance')) == 4
    assert [c[0] for c in api.calls] == ['GET', 'POST']
