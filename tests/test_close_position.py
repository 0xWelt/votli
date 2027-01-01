import json
from types import SimpleNamespace

import pytest

from tests.fixtures import bitget as bg
from tests.fixtures import bybit as by
from tests.fixtures import gate as gt
from tests.fixtures.close_position import command, config, position
from tests.fixtures.public import HOSTS, public
from tests.helpers import CLIENT_ID, ID, run
from tests.rest_helpers import Wire


VENUES = ('okx', 'bybit', 'bitget', 'gate')


def receipt(v: str, *, net: bool) -> object:
    if v == 'okx':
        return {
            'code': '0',
            'data': [{'instId': ID, 'clOrdId': CLIENT_ID, 'posSide': 'net' if net else 'short'}],
        }
    if v == 'gate':
        return gt.ORDER | {
            'status': 'finished',
            'is_close': True,
            'is_reduce_only': True,
            'text': 't-' + CLIENT_ID[:24],
        }
    if v == 'bybit':
        return by.reply({'orderId': 'abc-123', 'orderLinkId': CLIENT_ID})
    return bg.reply({'successList': [{'symbol': 'BTCUSDT', 'orderId': '123'}], 'failureList': []})


def wire_contract(api: Wire, *, net: bool) -> None:
    (idx,) = [i for i, c in enumerate(api.calls) if c[0] != 'GET']
    assert api.calls[idx][0] == 'POST'
    path = api.calls[idx][1]
    body = api.body(idx)
    if api.venue == 'okx':
        assert path.endswith('/trade/close-position')
        assert body == {
            'instId': ID,
            'mgnMode': 'cross',
            'posSide': 'net' if net else 'short',
            'autoCxl': False,
            'clOrdId': CLIENT_ID,
        }
    elif api.venue == 'bitget':
        assert path.endswith('/order/close-positions')
        assert body == {
            'productType': 'USDT-FUTURES',
            'symbol': 'BTCUSDT',
            **({} if net else {'holdSide': 'short'}),
        }
    elif api.venue == 'bybit':
        assert path.endswith('/order/create')
        assert body == {
            'symbol': 'BTCUSDT',
            'category': 'linear',
            'positionIdx': 0 if net else 2,
            'side': 'Buy',
            'orderType': 'Market',
            'qty': '0',
            'closeOnTrigger': True,
            'reduceOnly': True,
            'orderLinkId': CLIENT_ID,
        }
    else:
        assert path.endswith('/futures/usdt/orders')
        assert body == {
            'contract': gt.SYMBOL,
            'text': 't-' + CLIENT_ID[:24],
            'size': '0',
            'price': '0',
            'tif': 'ioc',
            **({'close': True} if net else {'auto_size': 'close_short', 'reduce_only': True}),
        }


@pytest.mark.parametrize('v', VENUES)
@pytest.mark.parametrize('net', [True, False])
@pytest.mark.parametrize('case', ['ok', 'stale', 'empty', 'timeout', 'malformed', 'mismatch'])
def test_close(
    v: str,
    monkeypatch: pytest.MonkeyPatch,
    case: str,
    capsys: pytest.CaptureFixture[str],
    *,
    net: bool,
) -> None:
    monkeypatch.setattr(
        'votli.products.derivatives.close.uuid4', lambda: SimpleNamespace(hex=CLIENT_ID)
    )
    api = public(monkeypatch, v)
    api.login()
    api.reply(*config(v, net=net), position(v, net=net, qty='0' if case == 'empty' else '2'))
    if case == 'timeout':
        api.reply(TimeoutError())
    elif case == 'malformed':
        api.reply({})
    elif case in ('ok', 'stale'):
        api.reply(receipt(v, net=net), position(v, net=net, qty='0' if case == 'ok' else '1'))
    cmd = command(v, net=net)
    if case == 'mismatch':
        cmd = (
            cmd.replace('--position-side short', '--position-side long')
            if v != 'okx' or net
            else cmd.replace('cross', 'isolated')
        )
    code = run(cmd)
    log = capsys.readouterr()
    assert code == (
        {'ok': 0, 'empty': 0, 'mismatch': 0 if v in ('okx', 'bitget') and not net else 1}.get(
            case, 6
        )
    ), log
    assert not api.queue
    if case in ('empty', 'mismatch'):
        if code == 0:
            assert json.loads(log.out)['status'] == 'unchanged'
        assert all(c[0] == 'GET' for c in api.calls)
    else:
        wire_contract(api, net=net)
        result = json.loads(log.out)
        assert result['positionFlat'] == (
            True if case == 'ok' else False if case == 'stale' else None
        )
        assert result['status'] == ('accepted' if case == 'ok' else 'unknown')


@pytest.mark.parametrize('v', VENUES)
def test_preview(
    v: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    api = Wire(monkeypatch, v, HOSTS[v])
    assert run(command(v), '') == 0
    data = json.loads(capsys.readouterr().out)
    assert data['scope'] == 'full_position'
    for flag in ('--quantity 1', '--unit base', '--order-type market'):
        with pytest.raises(SystemExit):
            run(command(v) + ' ' + flag)
    assert not api.calls


def test_bybit_close_cap(monkeypatch: pytest.MonkeyPatch) -> None:
    api = public(monkeypatch, 'bybit')
    api.login()
    api.reply(*config('bybit', net=False), position('bybit', net=False, qty='51'))
    assert run(command('bybit')) == 3
    assert all(c[0] == 'GET' for c in api.calls)


def test_no_sized_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    api = public(monkeypatch, 'binance')
    assert run(command('binance')) == 3
    assert not api.calls
