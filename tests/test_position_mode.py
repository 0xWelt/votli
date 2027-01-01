import json

import pytest

from tests.fixtures import bitget as bg
from tests.fixtures import bybit as by
from tests.fixtures import htx as ht
from tests.fixtures import kucoin as ku
from tests.fixtures import mexc as mx
from tests.fixtures.public import HOSTS, public
from tests.helpers import run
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


PRODUCTS = {
    'mexc': ('api.mexc.com', '/position/change_position_mode', 'MEXC futures'),
    'kucoin': ('api-futures.kucoin.com', '/api/v2/position/switchPositionMode', 'Classic futures'),
    'htx': ('api.hbdm.com', '/v5/position/mode', 'USDT-M'),
}


def states(venue: str, hedge: bool) -> tuple[object, dict[str, object], object]:
    if venue == 'mexc':
        value = 1 if hedge else 2
        return mx.good(value), {'positionMode': value}, {'success': True, 'code': 0}
    data: dict[str, object]
    if venue == 'kucoin':
        data = {'positionMode': str(int(hedge))}
        return ku.good({'positionMode': int(hedge)}), data, ku.good(data)
    data = {'position_mode': 'dual_side' if hedge else 'single_side'}
    return ht.v5(data), data, ht.v5(data)


@pytest.mark.parametrize('venue', list(PRODUCTS))
@pytest.mark.parametrize('hedge', [True, False])
@pytest.mark.parametrize(
    'case', ['accepted', 'rejected', 'unchanged', 'stale', 'timeout', 'echo', 'reread']
)
def test_product_switch(
    venue: str,
    hedge: bool,
    case: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    host, path, scope = PRODUCTS[venue]
    client = Wire(monkeypatch, venue, host)
    target = 'hedge' if hedge else 'one-way'
    cmd = f'--venue {venue} account set-position-mode --position-mode {target} --scope product'
    if case == 'accepted':
        assert run(cmd.replace('scope product', 'scope account')) == 3
        assert run(cmd + ' --symbol BTCUSDT') == 3
        capsys.readouterr()
        assert run(cmd, '') == 0
        data = json.loads(capsys.readouterr().out)
        assert data['scope'] == 'product'
        assert data['product'] == scope
        assert not client.calls
    client.login()
    before, _, wrong = states(venue, not hedge)
    after, body, ack = states(venue, hedge)
    if venue == 'mexc':
        wrong = {'success': True, 'code': 0, 'positionMode': 2 if hedge else 1}
    rejection = {
        'mexc': {'success': False, 'code': 2001},
        'kucoin': {'code': '400100'},
        'htx': {'code': 1067},
    }
    client.reply(
        *{
            'accepted': [before, ack, after],
            'unchanged': [after],
            'rejected': [before, rejection[venue]],
            'echo': [before, wrong],
            'stale': [before, ack, before],
            'timeout': [before, TimeoutError()],
            'reread': [before, ack, TimeoutError()],
        }[case]
    )
    success = case in ('accepted', 'unchanged')
    assert run(cmd) == (0 if success else 4 if case == 'rejected' else 6)
    out = capsys.readouterr()
    assert 'fake-' not in out.out + out.err
    result = json.loads(out.out)
    assert result['verified'] is success
    assert not client.queue
    assert sum(call[0] == 'POST' for call in client.calls) == int(case != 'unchanged')
    if case != 'unchanged':
        assert path in client.calls[1][1]
        assert client.body(1) == body
