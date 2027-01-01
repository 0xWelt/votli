"""HTX families have distinct REST envelopes and order scopes."""

import json
from urllib.parse import urlsplit

import pytest

from votli.exchanges.htx.trade import HTXOrders

from tests.fixtures.client_refs import check_reference, reference
from tests.fixtures.htx import (
    ACCOUNT,
    BAR,
    MODE,
    MS,
    NET,
    ORDER,
    PAIR,
    POS,
    SO,
    SPEC,
    SYM,
    TICK,
    P,
    S,
    ok,
    v5,
    verify,
)
from tests.helpers import run
from tests.rest_helpers import Wire


ENTRY = (
    P
    + 'trade place-order --symbol BTC-USDT --order-type limit --side buy --position-side long --quantity 3 --unit contract --margin-mode cross --price 100 --tp 120 --tp-type mark --tp-limit 121 --sl 80 --post-only'
)
CLOSE = (
    P
    + 'trade place-order --symbol BTC-USDT --order-type market --side sell --position-side long --quantity 3 --margin-mode cross --position-mode one-way'
)
CASH = (
    S
    + 'trade place-order --symbol BTCUSDT --side buy --unit quote --quantity 10 --order-type market'
)

DEPTH = {'status': 'ok', 'tick': {'asks': [[3, 5]], 'bids': [[2, 4]], 'ts': MS, 'version': 3}}
PRINT = {'id': 4, 'ts': MS, 'amount': 10, 'price': 100, 'direction': 'buy', 'trade-id': 9}


@pytest.fixture
def api(monkeypatch: pytest.MonkeyPatch) -> Wire:
    monkeypatch.setattr(HTXOrders, 'new_id', staticmethod(lambda: '45'))
    return Wire(monkeypatch, 'htx', 'api.hbdm.com')


@pytest.mark.parametrize(
    ('op', 'data'),
    [
        ('get-mark-price', [ok([BAR])]),
        ('get-ticker', [TICK, ok([BAR])]),
        ('get-index-price', [ok([{'contract_code': SYM, 'index_price': 101, 'index_ts': MS}])]),
        ('get-open-interest', [v5({'contract_code': SYM, 'volume': '8', 'amount': '0.008'})]),
        (
            'get-funding-rate',
            [v5([{'contract_code': SYM, 'funding_rate': '0.00008', 'funding_time': MS}])],
        ),
        (
            'get-funding-rate-history',
            [v5([{'contract_code': SYM, 'funding_rate': '-0.00001', 'funding_time': MS}])],
        ),
        ('get-recent-trades', [ok([{'data': [PRINT]}])]),
        ('get-order-book', [DEPTH]),
        ('get-candles', [ok([BAR])]),
    ],
)
def test_market(api: Wire, op: str, data: list[object]) -> None:
    api.reply(ok([SPEC]), *data)
    assert run(P + 'market ' + op + ' --symbol BTC-USDT', '') == 0
    assert not api.queue
    assert all('AccessKeyId' not in c[1] for c in api.calls)


def test_catalog(api: Wire) -> None:
    api.reply(
        ok([SPEC, SPEC | {'contract_type': 'this_week'}]), ok([SPEC | {'contract_status': 3}])
    )
    assert run(P + 'market get-instruments', '') == 0
    assert run(ENTRY, '--check') == 1
    api.host = 'api.huobi.pro'
    api.reply(ok([PAIR]))
    assert run(S + 'market get-instruments', '') == 0
    for op, response in [
        ('get-recent-trades', ok([{'data': [PRINT]}])),
        ('get-candles', ok([BAR])),
        ('get-order-book', DEPTH),
        ('get-ticker', TICK),
    ]:
        api.reply(ok([PAIR]), response)
        assert run(S + 'market ' + op + ' --symbol BTCUSDT', '') == 0


@pytest.mark.parametrize(
    ('reply', 'code'),
    [
        (v5(ORDER), 0),
        (v5(ORDER | {'client_order_id': '46'}), 6),
        (TimeoutError(), 6),
        ({'code': 1067}, 4),
        ({'code': 500}, 6),
    ],
)
def test_placement(api: Wire, reply: object, code: int, capsys: pytest.CaptureFixture[str]) -> None:
    assert run(ENTRY, '') == 0
    assert not api.calls
    capsys.readouterr()
    api.login()
    api.reply(ok([SPEC]), TICK, ok([BAR]), v5(MODE), reply)
    assert run(ENTRY) == code
    assert len(api.calls) == 5
    assert urlsplit(api.calls[-1][1]).path == '/v5/trade/order'
    verify(api)
    data = api.body()
    assert data['position_side'] == 'long'
    assert data['volume'] == '3'
    assert data['type'] == 'post_only'
    assert data['tp_trigger_price_type'] == 'market'
    assert data['tp_order_price'] == '121'
    assert data['sl_type'] == 'market'
    assert data['sl_trigger_price_type'] == 'last'
    output = capsys.readouterr()
    assert 'fake-' not in output.out + output.err
    if code == 6:
        assert '--client-id 45' in output.out


@pytest.mark.parametrize(
    ('change', 'code'),
    [
        ({}, 0),
        ({'available': '2'}, 1),
        ({'direction': 'sell'}, 1),
        ({'margin_mode': 'isolated'}, 1),
    ],
)
def test_net_close(api: Wire, change: dict[str, str], code: int) -> None:
    api.login()
    api.reply(ok([SPEC]), TICK, ok([BAR]), v5(NET), v5([POS | change]), v5(ORDER))
    assert run(CLOSE) == code
    if not code:
        assert api.body()['reduce_only'] == 1
        assert api.body()['position_side'] == 'both'
    else:
        assert all(c[0] == 'GET' for c in api.calls)


def test_private(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    api.login()
    api.reply(ok([SPEC]), TICK, ok([BAR]), v5(MODE), v5(ORDER), v5(ORDER))
    assert run(P + 'trade cancel-order --symbol BTC-USDT --order-ids 12') == 0
    assert api.body()['order_id'] == '12'
    lever = [POS | {'position_side': side, 'lever_rate': 4} for side in ('long', 'short')]
    for cmd, items in [
        ('account get-positions --symbol BTC-USDT', [[POS]]),
        ('account get-balance', [{'details': [{'currency': 'USDT', 'uid': 'PRIVATE'}]}]),
        ('account get-position-mode', [MODE]),
        ('account get-leverage --symbol BTC-USDT --margin-mode cross', [MODE, lever]),
        ('trade get-open-orders --symbol BTC-USDT', [[ORDER]]),
        ('trade get-order --symbol BTC-USDT --client-id 45', [ORDER]),
        (
            'trade get-open-algo-orders --symbol BTC-USDT',
            [[ORDER | {'type': t}] for t in ('tp', 'sl', 'tpsl')],
        ),
        ('trade get-fills --symbol BTC-USDT', [[ORDER]]),
    ]:
        api.reply(*map(v5, items))
        assert run(P + cmd, '') == 0
        verify(api)
    assert 'PRIVATE' not in capsys.readouterr().out


def test_cash_order(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    api.login()
    api.host = 'api.huobi.pro'
    api.reply(*map(ok, [[PAIR], [ACCOUNT], '10', [ACCOUNT], SO, [PAIR], [ACCOUNT], SO, '10']))
    assert run(CASH) == 0
    assert api.body()['account-id'] == '404'
    assert api.body()['type'] == 'buy-market'
    verify(api)
    result = capsys.readouterr()
    assert 'account-id' not in result.out + result.err
    assert run(json.loads(result.out)['lookup'].removeprefix('vt '), '') == 0
    assert run(S + 'trade cancel-order --symbol BTCUSDT --order-ids 10') == 0
    assert urlsplit(api.calls[-1][1]).path == '/v1/order/orders/10/submitcancel'


def test_wrong_account(api: Wire) -> None:
    api.login()
    api.host = 'api.huobi.pro'
    api.reply(ok([PAIR]), ok([ACCOUNT]), ok(SO | {'account-id': 405}))
    assert run(S + 'trade cancel-order --symbol BTCUSDT --order-ids 10') == 1
    assert all(c[0] == 'GET' for c in api.calls)


def test_cash_reads(api: Wire) -> None:
    api.host = 'api.huobi.pro'
    api.login()
    api.reply(
        ok([ACCOUNT]),
        ok(
            ACCOUNT
            | {
                'list': [
                    {'currency': 'btc', 'balance': '0.5', 'type': 'trade'},
                    {'currency': 'btc', 'balance': '0', 'type': 'frozen'},
                ]
            }
        ),
        ok([PAIR]),
        v5([{'symbol': 'btcusdt', 'actualMakerRate': '0.0005', 'actualTakerRate': '0.001'}]),
        ok([ACCOUNT]),
        ok([SO]),
        ok(
            [
                SO
                | {
                    'source': 'spot-api',
                    'order-id': 5,
                    'trade-id': 32,
                    'price': '100',
                    'filled-amount': '0.1',
                }
            ]
        ),
    )
    for cmd in (
        'account get-balance',
        'account get-fee-rates --symbol BTCUSDT',
        'trade get-open-orders --symbol BTCUSDT',
        'trade get-fills --symbol BTCUSDT',
    ):
        assert run(S + cmd, '') == 0


EXIT = S + 'trade place-algo-order --symbol BTCUSDT --quantity 1 --unit base --side '


@pytest.mark.parametrize(
    ('side', 'leg', 'level', 'op'),
    [
        ('sell', 'tp', '110', 'gte'),
        ('buy', 'sl', '110', 'gte'),
        ('sell', 'sl', '90', 'lte'),
        ('buy', 'tp', '90', 'lte'),
    ],
)
def test_independent_spot_exit(
    api: Wire, side: str, leg: str, level: str, op: str, capsys: pytest.CaptureFixture[str]
) -> None:
    api.host = 'api.huobi.pro'
    api.login()
    cmd = EXIT + side + f' --{leg} {level} --{leg}-limit {level}'
    api.reply(ok([PAIR]), TICK, ok([ACCOUNT]), ok('10'))
    assert run(cmd) == 0
    result = json.loads(capsys.readouterr().out)
    assert result['protectionVerified'] is False
    assert result['quantityUnit'] == 'base'
    plan = result['events'][0]
    assert plan['protection'] == 'standalone'
    assert 'account-id' not in plan['order']
    assert len(api.calls) == 4
    assert sum(method == 'POST' for method, *_ in api.calls) == 1
    assert api.body() == plan['order'] | {'account-id': '404'}
    assert api.body()['type'] == side + '-stop-limit'
    assert api.body()['operator'] == op
    assert api.body()['stop-price'] == level
    verify(api)
    api.reply(
        ok([ACCOUNT]), ok(SO | {'operator': op, 'type': side + '-stop-limit', 'stop-price': level})
    )
    assert run(result['lookup'].removeprefix('vt '), '') == 0
    assert json.loads(capsys.readouterr().out)['data'][0]['stop-price'] == level


def test_cash_exit_constraints(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    api.host = 'api.huobi.pro'
    for args in (
        '--sl 90',
        '--sl 90 --sl-limit 89 --sl-type mark',
        '--tp 110 --tp-limit 110 --sl 90 --sl-limit 89',
    ):
        assert run(EXIT + 'sell ' + args) == 3
    for args in (
        '',
        '--tp-limit 103',
        '--sl 80 --sl-type last --tp-type last',
        '--tp 90 --sl 110',
        '--tp 0',
    ):
        with pytest.raises(SystemExit):
            run(EXIT + 'sell ' + args)
    assert not api.calls
    capsys.readouterr()
    api.reply(ok([PAIR]), ok([PAIR]), TICK)
    assert run(EXIT + 'sell --sl 90.001 --sl-limit 89') == 1
    assert run(EXIT + 'sell --sl 110 --sl-limit 109') == 1
    assert len(api.calls) == 3
    api.login()
    api.reply(ok([PAIR]), TICK, ok([ACCOUNT]), TimeoutError())
    capsys.readouterr()
    assert run(EXIT + 'sell --sl 90 --sl-limit 89') == 6
    result = json.loads(capsys.readouterr().out)
    assert '--client-id' in result['lookup']
    assert sum(method == 'POST' for method, *_ in api.calls) == 1


def test_cash_client_reference(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    api.host = 'api.huobi.pro'
    api.login()
    ref = 'T' * 64
    api.reply(
        ok([PAIR]), ok([ACCOUNT]), TimeoutError(), ok([ACCOUNT]), ok(SO | {'client-order-id': ref})
    )
    assert run(CASH + ' --client-id ' + ref) == 6
    result = json.loads(capsys.readouterr().out)
    assert result['clOrdId'] == ref
    assert api.body()['client-order-id'] == ref
    assert run(result['lookup'].removeprefix('vt '), '') == 0
    assert api.params()['clientOrderId'] == [ref]
    assert len(api.calls) == 5
    with pytest.raises(SystemExit):
        run(CASH + ' --client-id ' + ref + 'x')


def test_derivative_client_reference(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    api.login()
    api.reply(ok([SPEC]), TICK, ok([BAR]), v5(MODE), TimeoutError())
    assert run(ENTRY + ' --client-id ' + reference('htx')) == 6
    check_reference(api, json.loads(capsys.readouterr().out))
    assert not api.queue


@pytest.mark.parametrize('bad', ['01234', '9223372036854775808', 'x1'])
def test_client_id_must_round_trip_as_int64(api: Wire, bad: str) -> None:
    with pytest.raises(SystemExit) as result:
        run(ENTRY + ' --client-id ' + bad)
    assert result.value.code == 2
    assert not api.calls


def test_derivative_months(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    offset = 8 * 3600000
    feb, mar = 1706745600000 - offset, 1709251200000 - offset
    cmd = (
        P
        + f'market get-candles --symbol BTC-USDT --interval 1M --start-time {feb} --end-time {mar}'
    )
    api.reply(ok([SPEC]), ok([BAR | {'id': feb // 1000}]))
    assert run(cmd, '') == 0
    result = json.loads(capsys.readouterr().out)
    assert result['count'] == 1
    assert api.params()['from'] == [str(feb // 1000)]
    assert api.params()['to'] == [str(mar // 1000 - 1)]
    assert 'size' not in api.params()
    api.reply(ok([SPEC]), ok([BAR | {'id': (feb + offset) // 1000}]))
    assert run(cmd, '') == 1


def test_derivative_span(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    start = 1704067200000 - 8 * 3600000
    end = start + 800 * 86400000
    api.reply(ok([SPEC]), ok([]))
    cmd = (
        P
        + f'market get-candles --symbol BTC-USDT --interval 1d --start-time {start} --end-time {end} --limit 1000'
    )
    assert run(cmd, '') == 0
    result = json.loads(capsys.readouterr().out)
    assert result['remainingWindows'] == [{'startMs': start + 730 * 86400000, 'endMs': end}]
    assert result['missingIntervals'] == 730


def test_no_spot_window(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    cmd = (
        S
        + 'market get-candles --symbol BTCUSDT --start-time 1704067200000 --end-time 1704070800000'
    )
    assert run(cmd, '') == 3
    assert json.loads(capsys.readouterr().out)['error']['capability'] == 'candle_window'
    assert not api.calls


def test_v5_settlement_seconds(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    start = 1704067200000
    cmd = P + f'market get-funding-rate-history --symbol {SYM} --start-time {start + 1}'
    api.reply(
        ok([SPEC]),
        v5([{'contract_code': SYM, 'funding_rate': '0.01', 'funding_time': start + 1000}]),
    )
    assert run(cmd + f' --end-time {start + 1001}', '') == 0
    assert api.params()['start_time'] == [str(start + 1000)]
    assert api.params()['end_time'] == [str(start + 1000)]
    assert json.loads(capsys.readouterr().out)['count'] == 1
    api.reply(ok([SPEC]))
    assert run(cmd + f' --end-time {start + 999}', '') == 0
    assert json.loads(capsys.readouterr().out)['count'] == 0
    assert len(api.calls) == 3
