"""Native option batch handling under one explicit series and position intent."""

import json

import pytest

from votli.cex.orders import Orders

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
