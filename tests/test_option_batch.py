"""Native option batch handling under one explicit series and position intent."""

import json

import pytest

from votli.products.derivatives.orders import Orders

from tests import test_options as o
from tests.helpers import run
from tests.rest_helpers import Wire


def api_for(venue: str, monkeypatch: pytest.MonkeyPatch) -> Wire:
    api = Wire(monkeypatch, venue, o.HOSTS[venue])
    ids = iter(['option1', 'option2'] * 4)
    monkeypatch.setattr(Orders, 'new_id', staticmethod(lambda: next(ids)))
    api.login()
    return api


def batch(v: str) -> str:
    p = (
        o.order(v)
        .partition(' --order-type')[0]
        .replace('trade place-order', 'trade place-batch-orders')
    )
    unit = 'base' if v == 'bybit' else 'contract'
    entries = '0.004 1 --order 0.1 2' if v == 'okx' else '5000 0.01 --order 5100 0.02'
    return p + ' --unit ' + unit + ' --order ' + entries


def cancel(v: str) -> str:
    return (
        o.prefix(v)
        + 'trade cancel-order --symbol '
        + o.SYMBOLS[v]
        + ' --position-mode one-way --order-ids 12 13'
    )


@pytest.fixture
def okx(monkeypatch: pytest.MonkeyPatch) -> Wire:
    return api_for('okx', monkeypatch)


ONE = {'clOrdId': 'option1', 'ordId': '12', 'sCode': '0'}
TWO = {'clOrdId': 'option2', 'ordId': '13', 'sCode': '0'}


@pytest.mark.parametrize(
    ('reply', 'code'),
    [
        (o.ok(TWO, ONE), 0),
        ({'code': '2', 'data': [{'clOrdId': 'option2', 'sCode': '51000'}, ONE]}, 5),
        (o.ok(ONE, ONE), 6),
        (o.ok(ONE, TWO | {'instId': o.LINEAR}), 6),
        (o.ok(ONE), 6),
        (TimeoutError(), 6),
    ],
)
def test_okx_batch(okx: Wire, reply: object, code: int, capsys: pytest.CaptureFixture[str]) -> None:
    cmd = batch('okx') + ' --post-only'
    assert run(cmd, '') == 0
    assert not okx.calls
    preview = json.loads(capsys.readouterr().out)
    o.ready(okx)
    okx.reply(reply)
    assert run(cmd) == code
    result = json.loads(capsys.readouterr().out)
    assert result['product'] == 'option'
    assert sum(m == 'POST' for m, *_ in okx.calls) == 1
    assert okx.calls[-1][1].endswith('/batch-orders')
    entries = json.loads(okx.calls[-1][3])
    assert entries == preview['nativeOrders']
    assert [row['px'] for row in entries] == ['0.004', '0.1']
    assert all(row['instId'] == o.OK and row['ordType'] == 'post_only' for row in entries)
    if code == 0:
        assert [row['ordId'] for row in result['results']] == ['12', '13']
        assert all('--product option trade get-order' in row['lookup'] for row in result['results'])


def test_okx_tick_bands(okx: Wire) -> None:
    cmd = batch('okx')
    o.spec(okx)
    assert run(cmd.replace('0.1 2', '0.1001 2'), '--check') == 1
    assert run(cmd + ' --order 0.2 1' * 19, '') == 3
    assert len(okx.calls) == 2


@pytest.mark.parametrize('bad', [True, False])
def test_exact_cancel(okx: Wire, *, bad: bool) -> None:
    item = o.TRADES['okx']
    o.spec(okx)
    okx.reply(
        o.CONFIG, o.ok(item), o.ok(item | {'ordId': '13', 'instId': o.LINEAR if bad else o.OK})
    )
    if not bad:
        okx.reply(o.ok(TWO, ONE))
    assert run(cancel('okx')) == (1 if bad else 0)
    assert not okx.queue
    if bad:
        assert all(m == 'GET' for m, *_ in okx.calls)
    else:
        assert okx.calls[-1][1].endswith('/cancel-batch-orders')
        assert json.loads(okx.calls[-1][3]) == [{'instId': o.OK, 'ordId': i} for i in ('12', '13')]


@pytest.fixture
def bybit(monkeypatch: pytest.MonkeyPatch) -> Wire:
    return api_for('bybit', monkeypatch)


def by_ack(case: str) -> object:
    if case == 'timeout':
        return TimeoutError()
    details = [{'code': 0}, {'code': 110007 if case == 'partial' else 0}]
    entries = [
        {'orderId': '12', 'orderLinkId': 'option1', 'category': 'option', 'symbol': o.BY},
        {
            'orderId': '12' if case == 'duplicate' else '13',
            'orderLinkId': 'option2',
            'symbol': o.BY,
            'category': 'linear' if case == 'other' else 'option',
        },
    ]
    if case == 'swapped':
        entries.reverse()
    if case == 'short':
        details.pop()
    return o.reply({'list': entries}) | {'retExtInfo': {'list': details}}


@pytest.mark.parametrize(
    ('case', 'code'),
    [
        ('success', 0),
        ('partial', 5),
        ('timeout', 6),
        ('other', 6),
        ('swapped', 6),
        ('duplicate', 6),
        ('short', 6),
    ],
)
@pytest.mark.parametrize('action', ['cancel', 'create'])
def test_option_batch_v5(
    bybit: Wire, case: str, code: int, action: str, capsys: pytest.CaptureFixture[str]
) -> None:
    if action == 'cancel':
        cmd = cancel('bybit')
        o.spec(bybit)
        bybit.reply(o.KEY, o.order_info('bybit'), o.order_info('bybit', orderId='13'))
    else:
        cmd = batch('bybit') + ' --post-only'
        o.ready(bybit)
    assert run(cmd, '') == 0
    preview = json.loads(capsys.readouterr().out)
    assert not bybit.calls
    bybit.reply(by_ack(case))
    assert run(cmd) == code
    result = json.loads(capsys.readouterr().out)
    assert result['product'] == 'option'
    assert sum(m == 'POST' for m, *_ in bybit.calls) == 1
    assert bybit.calls[-1][1].endswith('/v5/order/' + action + '-batch')
    assert bybit.body()['category'] == 'option'
    entries = bybit.body()['request']
    assert isinstance(entries, list)
    if action == 'create':
        assert preview['nativeOrders'] == entries
        assert all(
            'positionIdx' not in i and i['timeInForce'] == 'PostOnly' and i['symbol'] == o.BY
            for i in entries
        )
        assert [i['qty'] for i in entries] == ['0.01', '0.02']
    else:
        assert entries == [{'symbol': o.BY, 'orderId': i} for i in ('12', '13')]


def test_bybit_option_limit_and_scope(bybit: Wire) -> None:
    assert run(batch('bybit') + ' --order 5000 0.01' * 4, '') == 3
    assert run(cancel('bybit') + ' 14 15 16 17', '') == 3
    assert not bybit.calls
    o.spec(bybit)
    bybit.reply(
        o.KEY,
        o.order_info('bybit'),
        o.order_info('bybit', orderId='13', symbol=o.BY.replace('-C-', '-P-')),
    )
    assert run(cancel('bybit')) == 1
    assert not bybit.queue
    assert all(m == 'GET' for m, *_ in bybit.calls)


@pytest.fixture
def binance(monkeypatch: pytest.MonkeyPatch) -> Wire:
    return api_for('binance', monkeypatch)


BN1 = o.TRADES['binance'] | {'clientOrderId': 'option1', 'postOnly': True, 'status': 'ACCEPTED'}
BN2 = BN1 | {'orderId': 13, 'clientOrderId': 'option2', 'price': '5100', 'quantity': '0.020'}


@pytest.mark.parametrize(
    ('reply', 'code'),
    [
        ([BN2, BN1], 0),
        ([BN1, {'code': -2010, 'clientOrderId': 'option2'}], 5),
        ([BN1], 6),
        ([BN1, BN1], 6),
        ([BN1, BN2 | {'orderId': 12}], 6),
        ([BN1, BN2 | {'optionSide': 'PUT'}], 6),
        ([BN2, BN1 | {'quantity': '1'}], 6),
        ([BN1, BN2 | {'postOnly': False}], 6),
        ([BN1, BN2 | {'timeInForce': 'IOC'}], 6),
        ({'code': -1102}, 4),
        ({'code': -1007}, 6),
        (TimeoutError(), 6),
    ],
)
def test_eapi_orders(
    binance: Wire, reply: object, code: int, capsys: pytest.CaptureFixture[str]
) -> None:
    cmd = batch('binance') + ' --post-only'
    assert run(cmd, '') == 0
    preview = json.loads(capsys.readouterr().out)
    assert not binance.calls
    o.ready(binance)
    binance.reply(reply)
    assert run(cmd) == code
    result = json.loads(capsys.readouterr().out)
    assert sum(m == 'POST' for m, *_ in binance.calls) == 1
    assert '/eapi/v1/batchOrders?' in binance.calls[-1][1]
    entries = json.loads(binance.params()['orders'][0])
    assert entries == preview['nativeOrders']
    assert [i['clientOrderId'] for i in entries] == ['option1', 'option2']
    assert all(
        i['symbol'] == o.BN
        and i['postOnly'] is True
        and i['newOrderRespType'] == 'RESULT'
        and i['timeInForce'] == 'GTC'
        for i in entries
    )
    if code == 0:
        assert [i['ordId'] for i in result['results']] == ['12', '13']


@pytest.mark.parametrize('bad', [False, True])
def test_eapi_cancel(binance: Wire, *, bad: bool) -> None:
    o.spec(binance)
    binance.reply(BN1, BN2)
    binance.reply([BN2 | {'status': 'CANCELED'}, BN1 | {'status': 'NEW' if bad else 'CANCELED'}])
    assert run(cancel('binance')) == (6 if bad else 0)
    assert [m for m, *_ in binance.calls if m != 'GET'] == ['DELETE']
    assert '/eapi/v1/batchOrders?' in binance.calls[-1][1]
    assert binance.params()['orderIds'] == ['[12,13]']
    assert binance.params()['symbol'] == [o.BN]


def test_eapi_batch_limit(binance: Wire) -> None:
    assert run(batch('binance') + ' --order 5100 0.02' * 9, '') == 3
    assert not binance.calls
    o.spec(binance)
    binance.reply(BN1, BN2 | {'symbol': o.BN[:-1] + 'P'})
    assert run(cancel('binance')) == 1
    assert all(m == 'GET' for m, *_ in binance.calls)


def test_binance_unrelated_rejection(binance: Wire) -> None:
    o.ready(binance)
    binance.reply({'code': -1102, 'clientOrderId': 'unrelated'})
    assert run(o.order('binance')) == 6
    assert sum(m == 'POST' for m, *_ in binance.calls) == 1
