"""Exact option archives preserve the right, maturity and price basis."""

import json
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from votli.cex.binance import option_history as ehistory

from tests import test_bybit as by
from tests import test_options as o
from tests import test_order_history as orders
from tests.helpers import run
from tests.rest_helpers import Wire


@pytest.fixture
def okx(monkeypatch: pytest.MonkeyPatch) -> Wire:
    api = Wire(monkeypatch, 'okx', o.HOSTS['okx'])
    api.login()
    monkeypatch.setattr('votli.cex.order_history.recent', lambda: (orders.START, orders.END))
    return api


@pytest.mark.parametrize('symbol', [o.OK, o.LINEAR, o.OK[:-1] + 'P'])
@pytest.mark.parametrize(
    ('cmd', 'entry'),
    [
        ('account get-bills', {'billId': '99', 'ccy': 'BTC'}),
        ('trade get-fill-history', {'billId': '712', 'feeCcy': 'OKB'}),
        ('account get-position-history', {'uTime': str(orders.END)}),
        (
            'trade get-order-history',
            orders.ORDER
            | {
                'posSide': 'net',
                'tdMode': 'cash',
                'pxType': 'pxVol',
                'pxVol': '0.5',
                'ordType': 'mmp',
            },
        ),
    ],
)
def test_okx_option_archive(
    okx: Wire, cmd: str, symbol: str, entry: dict[str, object], capsys: pytest.CaptureFixture[str]
) -> None:
    okx.reply(o.ok(entry | {'instId': symbol, 'instType': 'OPTION', 'secret_field': 'omit'}))
    assert run(o.prefix('okx') + cmd + ' --symbol ' + symbol + ' --export-dir .', '') == 0
    result = json.loads(capsys.readouterr().out)
    assert okx.params()['instId'] == [symbol]
    assert okx.params()['instType'] == ['OPTION']
    report = json.loads(Path(result['file']).read_text())
    assert report['count'] == 1
    assert report['settle'] == ('USD' if symbol == o.LINEAR else 'BTC')
    assert report['optionType'] == ('call' if symbol.endswith('C') else 'put')
    assert report['strikePrice'] == '50000'
    assert 'omit' not in str(report)
    if cmd == 'trade get-order-history':
        item = report['data'][0]
        assert item['pxType'] == 'pxVol'
        assert item['pxVol'] == '0.5'
        assert item['ordType'] == 'mmp'
    elif cmd == 'account get-position-history':
        assert report['historyKind'] == 'updates'


@pytest.mark.parametrize(
    'bad',
    [
        {'instId': o.LINEAR},
        {'instType': 'FUTURES'},
        {'instFamily': 'BTC-USD_UM'},
        {'optType': 'P'},
        {'stk': '51000'},
        {'settleCcy': 'USDT'},
    ],
)
def test_okx_scope(okx: Wire, bad: dict[str, object]) -> None:
    okx.reply(o.ok({'instId': o.OK, 'instType': 'OPTION', 'billId': '135'} | bad))
    assert (
        run(o.prefix('okx') + 'trade get-fill-history --symbol ' + o.OK + ' --export-dir .', '')
        == 1
    )
    assert not list(Path.cwd().glob('vt-*.json'))


MS = by.BYBIT_END
CLOSED = {
    'symbol': o.BY,
    'side': 'Sell',
    'qty': '0.1',
    'closeTime': MS - 1,
    'openTime': MS - 2000,
    'totalOpenFee': '1.25',
    'deliveryFee': '0.3',
    'totalCloseFee': '0',
    'totalPnl': '-2.105',
    'deliveryPrice': '54200',
    'private': 'omit',
}
BY_P = o.prefix('bybit')
BY_CLOSED = BY_P + 'account get-position-history --symbol ' + o.BY


def page(*entries: object, cursor: str = '') -> object:
    return by.reply({'list': list(entries), 'category': 'option', 'nextPageCursor': cursor})


@pytest.fixture
def bybit(monkeypatch: pytest.MonkeyPatch) -> Wire:
    api = Wire(monkeypatch, 'bybit', o.HOSTS['bybit'])
    api.login()
    monkeypatch.setattr('votli.cex.bybit.read.time.time_ns', lambda: MS * 1000000)
    monkeypatch.setattr('votli.cex.bybit.read.sleep', AsyncMock())
    return api


@pytest.mark.parametrize(
    ('cmd', 'path', 'item'),
    [
        (
            'account get-bills',
            'account/transaction-log',
            {'category': 'option', 'currency': 'USDT', 'id': '541', 'transactionTime': MS - 100},
        ),
        ('trade get-order-history', 'order/history', by.PAST | {'orderIv': '0.83'}),
        ('trade get-fill-history', 'execution/list', {'execId': '1', 'execTime': MS - 10}),
        ('account get-position-history', 'position/get-closed-positions', CLOSED),
    ],
)
def test_bybit_history(
    bybit: Wire, cmd: str, path: str, item: dict[str, object], capsys: pytest.CaptureFixture[str]
) -> None:
    bybit.reply(page(item | {'symbol': o.BY}))
    if 'order-history' in cmd:
        bybit.reply(page())
    assert run(BY_P + cmd + ' --symbol ' + o.BY, '') == 0
    report = json.loads(capsys.readouterr().out)
    assert report['count'] == 1
    assert report['settle'] == 'USDT'
    assert report['premiumCurrency'] == 'USDT'
    assert 'omit' not in str(report)
    assert bybit.params(0)['category'] == ['option']
    assert bybit.calls[0][1].split('?')[0].endswith('/v5/' + path)
    if 'order-history' in cmd:
        assert report['data'][0]['orderIv'] == '0.83'
    if 'position-history' in cmd:
        assert report['data'][0]['deliveryFee'] == '0.3'
        assert report['data'][0]['totalPnl'] == '-2.105'
    assert not bybit.queue


def test_closed_cursor(bybit: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    bybit.reply(page(CLOSED, cursor='19%3A1'), page(CLOSED | {'closeTime': MS - 2}))
    assert run(BY_CLOSED + f' --start-time {MS - 5} --end-time {MS}', '') == 0
    assert bybit.params()['endTime'] == [str(MS - 1)]
    assert bybit.params()['cursor'] == ['19:1']
    assert json.loads(capsys.readouterr().out)['count'] == 2


@pytest.mark.parametrize(
    'bad',
    [
        {'side': 'Long'},
        {'symbol': o.BY.replace('-C-', '-P-')},
        {'qty': '0'},
        {'settleCoin': 'USDC'},
        {'totalPnl': 'nan'},
        {'closeTime': MS + 1},
        {'openTime': MS},
    ],
)
def test_wrong_closed_option(bybit: Wire, bad: dict[str, object]) -> None:
    bybit.reply(page(CLOSED | bad))
    assert run(BY_CLOSED, '') == 1


def test_duplicate_closes(bybit: Wire) -> None:
    bybit.reply(page(CLOSED, cursor='abc'), page(CLOSED))
    assert run(BY_CLOSED, '') == 1
    assert len(bybit.calls) == 2


@pytest.mark.parametrize(
    'raw',
    [
        page(cursor='x'),
        page({'symbol': o.BY, 'execTime': MS + 1, 'execId': '1'}),
        page({'symbol': o.BY, 'execTime': MS}),
        page({'symbol': o.BN, 'execTime': MS, 'execId': '1'}),
    ],
)
def test_bad_option_fill(bybit: Wire, raw: object) -> None:
    bybit.reply(raw)
    assert run(BY_P + 'trade get-fill-history --symbol ' + o.BY, '') == 1
    assert len(bybit.calls) == 1


BN_CMD = o.prefix('binance')
BN_ORDER = {
    'symbol': o.BN,
    'orderId': 12,
    'status': 'ACCEPTED',
    'quantity': '1',
    'executedQty': '0',
    'price': '9900',
    'side': 'BUY',
    'optionSide': 'CALL',
    'quoteAsset': 'USDT',
    'createTime': MS - 1,
    'updateTime': MS,
}
BN_FILL = {
    'symbol': o.BN,
    'id': 19,
    'orderId': 12,
    'tradeId': 21,
    'side': 'BUY',
    'quantity': '0.5',
    'price': '9100',
    'fee': '-0.75',
    'time': MS - 1,
}
BN_BILL = {
    'id': 23,
    'symbol': o.BN,
    'amount': '-0.75',
    'asset': 'USDT',
    'type': 'FEE',
    'createDate': MS - 1,
}


@pytest.fixture
def eapi(monkeypatch: pytest.MonkeyPatch) -> Wire:
    api = Wire(monkeypatch, 'binance', o.HOSTS['binance'])
    api.login()
    monkeypatch.setattr(ehistory.order_history, 'recent', lambda: (MS - 604800000, MS))
    monkeypatch.setattr(ehistory, 'sleep', AsyncMock())
    return api


@pytest.mark.parametrize(
    ('cmd', 'path', 'item'),
    [
        ('trade get-fill-history', 'userTrades', BN_FILL),
        ('account get-bills', 'bill', BN_BILL),
        ('trade get-order-history', 'historyOrders', BN_ORDER),
    ],
)
def test_eapi(
    eapi: Wire, cmd: str, path: str, item: dict[str, object], capsys: pytest.CaptureFixture[str]
) -> None:
    eapi.reply([item | {'private': 'NOT_FOR_EXPORT'}])
    assert run(BN_CMD + cmd + ' --symbol ' + o.BN, '') == 0
    report = json.loads(capsys.readouterr().out)
    assert report['source'] == '/eapi/v1/' + path
    assert eapi.calls[0][1].split('?')[0].endswith(report['source'])
    assert report['count'] == 1
    assert 'NOT_FOR_EXPORT' not in str(report)
    assert eapi.params()['endTime'] == [str(MS - 1)]
    if cmd == 'account get-bills':
        assert report['scope'] == 'contract_attributed'
        assert eapi.params()['currency'] == ['USDT']
    else:
        assert eapi.params()['symbol'] == [o.BN]


def test_eapi_attributed(eapi: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    eapi.reply(
        [BN_BILL, {'id': 555, 'type': 'TRANSFER'}, BN_BILL | {'symbol': o.BN[:-1] + 'P', 'id': 556}]
    )
    assert run(BN_CMD + 'account get-bills --symbol ' + o.BN, '') == 0
    assert json.loads(capsys.readouterr().out)['data'] == [BN_BILL]


def test_eapi_split(
    eapi: Wire, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(ehistory, 'PAGE', 2)
    early = BN_FILL | {'id': 17, 'tradeId': 24, 'time': MS - 604800000}
    eapi.reply([BN_FILL, early], [early], [BN_FILL])
    assert run(BN_CMD + 'trade get-fill-history --symbol ' + o.BN, '') == 0
    assert json.loads(capsys.readouterr().out)['count'] == 2
    assert int(eapi.params(1)['endTime'][0]) + 1 == int(eapi.params(2)['startTime'][0])


@pytest.mark.parametrize(
    'change',
    [
        {'optionSide': 'PUT'},
        {'quoteAsset': 'BTC'},
        {'symbol': o.BN[:-1] + 'P'},
        {'createTime': MS},
        {'updateTime': MS - 2},
        {'executedQty': '2'},
        {'orderId': 0},
    ],
)
def test_option_history_mismatch(eapi: Wire, change: dict[str, object]) -> None:
    eapi.reply([BN_ORDER | change])
    assert run(BN_CMD + 'trade get-order-history --symbol ' + o.BN + ' --export-dir .', '') == 1
    assert not list(Path.cwd().glob('vt-*.json'))
