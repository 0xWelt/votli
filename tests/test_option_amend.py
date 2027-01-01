"""Option edits target an existing native order and preserve its pricing basis."""

import json

import pytest

from tests.fixtures import options as o
from tests.fixtures.options import by_ack
from tests.helpers import run
from tests.rest_helpers import Wire


OK = o.TRADES['okx'] | {
    'pxType': 'px',
    'ordType': 'limit',
    'posSide': 'net',
    'tdMode': 'isolated',
    'state': 'partially_filled',
    'sz': '4',
    'accFillSz': '2',
}
OK_SUFFIX = f' --symbol {o.OK} --position-mode one-way --unit contract '
AMEND = o.prefix('okx') + 'trade amend-order' + OK_SUFFIX + '--order-id 12'
BATCH = (
    o.prefix('okx') + 'trade amend-batch-orders' + OK_SUFFIX + '--order 12 - 3 --order 13 0.0049 -'
)
FIRST = {'ordId': '12', 'sCode': '0'}
SECOND = {'ordId': '13', 'sCode': '0'}


@pytest.fixture
def okx(monkeypatch: pytest.MonkeyPatch) -> Wire:
    api = Wire(monkeypatch, 'okx', o.HOSTS['okx'])
    api.login()
    return api


@pytest.mark.parametrize(
    ('reply', 'code'),
    [
        (o.ok(SECOND, FIRST), 0),
        (o.ok(FIRST, FIRST), 6),
        ({'code': '2', 'data': [FIRST, SECOND | {'sCode': '51401'}]}, 5),
        (TimeoutError(), 6),
    ],
)
def test_option_amend_batch(
    okx: Wire, reply: object, code: int, capsys: pytest.CaptureFixture[str]
) -> None:
    rows = [o.ok(OK), o.ok(OK | {'ordId': '13', 'ordType': 'post_only'})]
    o.spec(okx)
    okx.reply(o.CONFIG, *rows)
    o.spec(okx)
    okx.reply(*rows, reply)
    assert run(BATCH) == code
    result = json.loads(capsys.readouterr().out)
    assert result['product'] == 'option'
    assert result['premiumCurrency'] == 'BTC'
    assert sum(m == 'POST' for m, *_ in okx.calls) == 1
    assert okx.calls[-1][1].endswith('/amend-batch-orders')
    assert json.loads(okx.calls[-1][3]) == [
        {'ordId': '12', 'instId': o.OK, 'newSz': '3'},
        {'ordId': '13', 'instId': o.OK, 'newPx': '0.0049'},
    ]
    if code in (0, 6):
        assert result['results'][1]['lookup'].endswith('--order-id 13')


@pytest.mark.parametrize(
    'edit',
    [
        {'pxType': 'pxUsd'},
        {'pxType': 'pxVol'},
        {'ordType': 'market'},
        {'state': 'filled'},
        {'instId': o.LINEAR},
        {'ordId': '13'},
        {'accFillSz': '3'},
        {'px': '0.11'},
        {},
    ],
)
def test_okx_option_edit(okx: Wire, edit: dict[str, object]) -> None:
    o.spec(okx)
    okx.reply(o.CONFIG, o.ok(OK))
    o.spec(okx)
    okx.reply(o.ok(OK | {'pxVol': '0.42'} | edit), o.ok(FIRST))
    assert run(AMEND + ' --quantity 3') == (1 if edit else 0)
    if edit:
        assert all(m == 'GET' for m, *_ in okx.calls)
    else:
        assert okx.calls[-1][1].endswith('/amend-order')
        assert json.loads(okx.calls[-1][3]) == {'ordId': '12', 'instId': o.OK, 'newSz': '3'}


def test_amend_check(okx: Wire) -> None:
    assert run(AMEND + ' --price 0.2', '') == 0
    assert not okx.calls
    for args in (' --price 0.0051', ' --quantity 1.01'):
        o.spec(okx)
        assert run(AMEND + args, '--check') == 1
    o.spec(okx)
    okx.reply(o.CONFIG, o.ok(OK))
    assert run(AMEND + ' --price 0.1') == 1
    assert not okx.queue
    assert all(m == 'GET' for m, *_ in okx.calls)


BY = o.TRADES['bybit'] | {
    'placeType': 'price',
    'orderIv': '0.51',
    'orderType': 'Limit',
    'side': 'Sell',
    'cumExecQty': '0.01',
    'qty': '0.03',
    'leavesQty': '0.02',
    'orderStatus': 'PartiallyFilled',
    'reduceOnly': False,
    'takeProfit': '4000',
}
BY_SUFFIX = f' --symbol {o.BY} --position-mode one-way --unit base '
BY_AMEND = o.prefix('bybit') + 'trade amend-order' + BY_SUFFIX + '--order-id 12 --quantity 0.02'
BY_BATCH = (
    o.prefix('bybit')
    + 'trade amend-batch-orders'
    + BY_SUFFIX
    + '--order 12 - 0.02 --order 13 4995 -'
)


@pytest.fixture
def bybit(monkeypatch: pytest.MonkeyPatch) -> Wire:
    api = Wire(monkeypatch, 'bybit', o.HOSTS['bybit'])
    api.login()
    return api


@pytest.mark.parametrize(
    ('case', 'code'),
    [
        ('success', 0),
        ('partial', 5),
        ('timeout', 6),
        ('other', 6),
        ('swapped', 6),
        ('duplicate', 6),
    ],
)
def test_bybit_edit_many(bybit: Wire, case: str, code: int) -> None:
    items = [o.by(BY), o.by(BY | {'orderId': '13', 'reduceOnly': True})]
    o.spec(bybit)
    bybit.reply(o.KEY, *items)
    o.spec(bybit)
    bybit.reply(*items, by_ack(case))
    assert run(BY_BATCH) == code
    assert sum(m == 'POST' for m, *_ in bybit.calls) == 1
    assert bybit.calls[-1][1].endswith('/order/amend-batch')
    assert bybit.body() == {
        'category': 'option',
        'request': [
            {'symbol': o.BY, 'orderId': '12', 'qty': '0.02'},
            {'symbol': o.BY, 'orderId': '13', 'price': '4995'},
        ],
    }


@pytest.mark.parametrize(
    'change',
    [
        {'placeType': 'iv'},
        {'cumExecQty': '0.02', 'leavesQty': '0.01'},
        {'leavesQty': '0.01'},
        {'orderType': 'Market'},
        {'price': '4800'},
        {'takeProfit': '0'},
        {'orderStatus': 'Filled'},
        {'side': 'Buy'},
        {},
    ],
)
def test_bybit_edit_one(bybit: Wire, change: dict[str, object]) -> None:
    o.spec(bybit)
    bybit.reply(o.KEY, o.by(BY))
    o.spec(bybit)
    bybit.reply(o.by(BY | {'orderIv': '0.50'} | change), o.reply({'orderId': '12'}))
    assert run(BY_AMEND) == (1 if change else 0)
    if change:
        assert all(m == 'GET' for m, *_ in bybit.calls)
    else:
        assert bybit.calls[-1][1].endswith('/order/amend')
        assert bybit.body() == {
            'category': 'option',
            'symbol': o.BY,
            'orderId': '12',
            'qty': '0.02',
        }


def test_bybit_edit_max(bybit: Wire) -> None:
    assert run(BY_BATCH + ''.join(f' --order {i} - 0.02' for i in range(14, 18)), '') == 3
    assert not bybit.calls


GA_EDIT = (
    o.prefix('gate')
    + f'trade amend-order --symbol {o.GA} --position-mode one-way --order-id 12 --unit contract --price 5400 --quantity 3'
)
GA = o.TRADES['gate'] | {'is_close': False, 'size': -2, 'left': 2, 'tif': 'gtc'}


@pytest.fixture
def gate(monkeypatch: pytest.MonkeyPatch) -> Wire:
    api = Wire(monkeypatch, 'gate', o.HOSTS['gate'])
    api.login()
    return api


@pytest.mark.parametrize('direction', [-1, 1])
@pytest.mark.parametrize('case', ['ok', 'wrong', 'price', 'timeout', 'flag'])
def test_gate_preserve_size_sign(gate: Wire, direction: int, case: str) -> None:
    entry = GA | {'size': direction * 2, 'is_reduce_only': True}
    o.spec(gate)
    gate.reply(entry)
    o.spec(gate, {'mark_price_up': '6400'})
    gate.reply(
        entry,
        TimeoutError()
        if case == 'timeout'
        else entry
        | {
            'size': direction * (-3 if case == 'wrong' else 3),
            'price': '5300' if case == 'price' else '5400',
            'is_reduce_only': case != 'flag',
        },
    )
    assert run(GA_EDIT) == (0 if case == 'ok' else 6)
    assert sum(m == 'PUT' for m, *_ in gate.calls) == 1
    assert gate.calls[-1][1].endswith('/options/orders/12')
    assert gate.body() == {'contract': o.GA, 'price': '5400', 'size': direction * 3}


@pytest.mark.parametrize(
    ('change', 'code'),
    [
        ({'left': 1}, 3),
        ({'size': 2}, 1),
        ({'is_close': True}, 1),
        ({'tif': 'ioc'}, 1),
        ({'price': '5300'}, 1),
        ({'contract': o.GA[:-1] + 'P'}, 1),
    ],
)
def test_gate_stale_option(gate: Wire, change: dict[str, object], code: int) -> None:
    o.spec(gate)
    gate.reply(GA)
    o.spec(gate)
    gate.reply(GA | change)
    assert run(GA_EDIT) == code
    assert not gate.queue
    assert all(m == 'GET' for m, *_ in gate.calls)


def test_gate_option_constraints(gate: Wire) -> None:
    assert run(GA_EDIT.partition(' --quantity')[0]) == 3
    assert not gate.calls
    o.spec(gate)
    assert run(GA_EDIT.replace('quantity 3', 'quantity 3.1'), '--check') == 1
    o.spec(gate)
    gate.reply(GA)
    o.spec(gate, {'mark_price_up': '5250'})
    assert run(GA_EDIT) == 1
    assert not gate.queue
    assert all(m == 'GET' for m, *_ in gate.calls)


def test_gate_edit_scope(capsys: pytest.CaptureFixture[str]) -> None:
    assert run(o.prefix('gate') + 'capabilities', '') == 0
    caps = json.loads(capsys.readouterr().out)['venues']['gate']
    assert caps['amendUnfilledOnly']
    assert not caps['partialAmend']
    with pytest.raises(SystemExit) as exc:
        run(o.prefix('gate') + 'trade amend-order --help', '')
    assert exc.value.code == 0
    assert '仅限尚未成交' in capsys.readouterr().out
