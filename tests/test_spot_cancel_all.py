"""Symbol-only mass cancellations. No account-wide or per-ID fallback."""

import json
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

import pytest

from tests.fixtures import htx as ht
from tests.fixtures import kucoin as ku
from tests.fixtures import mexc as mx
from tests.fixtures import spot as fx
from tests.helpers import run
from tests.rest_helpers import Wire


if TYPE_CHECKING:
    from votli.core.values import Row


@pytest.fixture(params=['binance', 'mexc'])
def api(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> Wire:
    return Wire(monkeypatch, request.param, 'api.' + request.param + '.com')


def cmd(v: str, kind: str = 'all', symbol: str = 'BTCUSDT') -> str:
    return fx.prefix(v) + f'trade cancel-all-orders --symbol {symbol} --order-kind {kind}'


def pair(v: str) -> object:
    return fx.product(v) if v == 'binance' else mx.CASH


def live(v: str) -> Row:
    return fx.record(v) if v == 'binance' else dict(mx.SO)


def test_explicit_all(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    v = api.venue
    assert run(cmd(v), '') == 0
    plan = json.loads(capsys.readouterr().out)
    assert plan['scope'] == 'symbol'
    assert plan['orderKind'] == 'all'
    assert plan['lookup'] == f'vt --venue {v} --product spot trade get-open-orders --symbol BTCUSDT'
    assert run(cmd(v, 'ordinary')) == 3
    assert not api.calls
    api.reply(pair(v))
    assert run(cmd(v), '--check') == 0
    assert len(api.calls) == 1


def test_empty_scope(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    api.login()
    api.reply(pair(api.venue), [])
    assert run(cmd(api.venue)) == 0
    assert json.loads(capsys.readouterr().out)['status'] == 'unchanged'
    assert [method for method, *_ in api.calls] == ['GET', 'GET']


@pytest.mark.parametrize(
    'case',
    ['ok', 'still_live', 'wrong', 'unrelated', 'duplicate', 'missing', 'timeout', 'wrong_status'],
)
def test_cancel_scoped(api: Wire, case: str, capsys: pytest.CaptureFixture[str]) -> None:
    v = api.venue
    api.login()
    item = live(v)
    canceled = item | {'status': 'CANCELED', 'note': 'sensitive'}
    page = {
        'ok': [canceled],
        'wrong': [canceled | {'symbol': 'ETHUSDT'}],
        'still_live': [canceled],
        'unrelated': [canceled | {'orderId': '765'}],
        'duplicate': [canceled, canceled],
        'timeout': TimeoutError(),
        'wrong_status': [item],
        'missing': [],
    }[case]
    api.reply(pair(v), [item], page, [item] if case == 'still_live' else [])
    assert run(cmd(v)) == (0 if case == 'ok' else 6)
    out = capsys.readouterr().out
    assert 'sensitive' not in out
    report = json.loads(out)
    assert report['events'][0]['before']['count'] == 1
    assert report['scopeEmpty'] is (
        True if case == 'ok' else False if case == 'still_live' else None
    )
    assert [m for m, *_ in api.calls].count('DELETE') == 1
    assert urlsplit(api.calls[2][1]).path == '/api/v3/openOrders'
    assert api.params(2)['symbol'] == ['BTCUSDT']
    assert 'orderId' not in api.params(2)


@pytest.mark.parametrize('case', ['complete', 'mismatched', 'active'])
def test_linked_orders(api: Wire, case: str) -> None:
    v = api.venue
    api.login()
    item = live(v)
    other = item | {'orderId': 990}
    group = {
        'symbol': 'BTCUSDT',
        'listStatusType': 'ALL_DONE',
        'listOrderStatus': 'EXECUTING' if case == 'active' else 'ALL_DONE',
        'orders': [item, other],
        'orderReports': [
            item | {'status': 'CANCELED'},
            other | {'status': 'CANCELED', 'orderId': 995 if case == 'mismatched' else 990},
        ],
    }
    api.reply(pair(v), [item, other], [group], [])
    assert run(cmd(v)) == (0 if case == 'complete' else 6)
    assert [m for m, *_ in api.calls].count('DELETE') == 1


def test_no_account_scope(api: Wire) -> None:
    with pytest.raises(SystemExit):
        run(cmd(api.venue).replace('--symbol BTCUSDT', ''))
    assert not api.calls


@pytest.mark.parametrize('case', ['ok', 'partial', 'wrong_account', 'empty', 'mismatch'])
def test_gate_account(monkeypatch: pytest.MonkeyPatch, case: str) -> None:
    client = Wire(monkeypatch, 'gate', fx.ORIGINS['gate'])
    client.login()
    item = fx.record('gate')
    first = item | {'succeeded': True, 'status': 'cancelled'}
    second = item | {'id': '456'}
    results = [
        first,
        second
        | {
            'succeeded': case != 'partial',
            'status': 'closed',
            'account': 'unified' if case == 'wrong_account' else 'spot',
            'id': '999' if case == 'mismatch' else '456',
        },
    ]
    client.reply(fx.product('gate'), [item, second], [] if case == 'empty' else results, [])
    assert run(cmd('gate', 'ordinary', 'BTC_USDT')) == {'ok': 0, 'partial': 5}.get(case, 6)
    assert client.params(2) == {'currency_pair': ['BTC_USDT'], 'account': ['spot']}
    assert [m for m, *_ in client.calls].count('DELETE') == 1


@pytest.mark.parametrize('case', ['ok', 'wrong', 'still_tpsl'])
def test_bitget_asynchronous(monkeypatch: pytest.MonkeyPatch, case: str) -> None:
    client = Wire(monkeypatch, 'bitget', fx.ORIGINS['bitget'])
    client.login()
    item = fx.record('bitget')
    stop = item | {'orderId': '999', 'tpslType': 'tpsl'}
    client.reply(
        fx.product('bitget'),
        fx.bitget([item]),
        fx.bitget([stop]),
        fx.bitget({'symbol': 'ETHUSDT' if case == 'wrong' else 'BTCUSDT'}),
        fx.bitget([]),
        fx.bitget([stop] if case == 'still_tpsl' else []),
    )
    assert run(cmd('bitget')) == (0 if case == 'ok' else 6)
    assert client.params(1)['tpslType'] == ['normal']
    assert client.params(2)['tpslType'] == ['tpsl']
    assert client.body(3) == {'symbol': 'BTCUSDT'}
    assert urlsplit(client.calls[3][1]).path == '/api/v2/spot/trade/cancel-symbol-order'
    assert [m for m, *_ in client.calls].count('POST') == 1


@pytest.mark.parametrize(('data', 'code'), [('success', 0), ('', 6), (None, 6)])
def test_kucoin_symbol_only(monkeypatch: pytest.MonkeyPatch, data: object, code: int) -> None:
    client = Wire(monkeypatch, 'kucoin', 'api.kucoin.com')
    client.login()
    client.reply(*map(ku.good, [ku.SPOT, [ku.SO], data, []]))
    assert run(cmd('kucoin', 'ordinary', 'BTC-USDT')) == code
    assert client.params(2) == {'symbol': ['BTC-USDT']}
    assert urlsplit(client.calls[2][1]).path == '/api/v1/hf/orders'
    assert [m for m, *_ in client.calls].count('DELETE') == 1


@pytest.mark.parametrize(
    ('failed', 'cursor', 'code'),
    [(0, -1, 0), (1, -1, 5), (0, 213, 5), (0, None, 6), (True, -1, 6), (100, -1, 6)],
)
def test_htx_not_replayed(
    monkeypatch: pytest.MonkeyPatch,
    failed: int,
    cursor: int | None,
    code: int,
    capsys: pytest.CaptureFixture[str],
) -> None:
    client = Wire(monkeypatch, 'htx', 'api.huobi.pro')
    client.login()
    data = {'success-count': 1, 'failed-count': failed, 'next-id': cursor}
    client.reply(ht.ok([ht.PAIR]), ht.ok([ht.ACCOUNT]), ht.ok([ht.SO]), ht.ok(data), ht.ok([]))
    assert run(cmd('htx')) == code
    assert 'account-id' not in capsys.readouterr().out
    assert client.body(3) == {'account-id': '404', 'symbol': 'btcusdt', 'size': 100}
    assert [m for m, *_ in client.calls].count('POST') == 1


@pytest.mark.parametrize(
    ('venue', 'symbol'),
    [('bybit', 'BTCUSDT'), ('okx', 'BTC-USDT'), ('kraken', 'XBTUSD'), ('coinbase', 'BTC-USD')],
)
def test_no_wider_action(monkeypatch: pytest.MonkeyPatch, venue: str, symbol: str) -> None:
    client = Wire(monkeypatch, venue, 'unused.test')
    assert run(cmd(venue, 'ordinary', symbol)) == 3
    assert not client.calls
