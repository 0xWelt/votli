"""Cash orders have their own timestamps, native statuses and size denominations."""

import asyncio
import json
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING
from unittest.mock import AsyncMock
from urllib.parse import urlsplit

import pytest

from votli import create_exchange
from votli.products.spot import records

from tests.fixtures import htx as ht
from tests.fixtures import kucoin as ku
from tests.fixtures import mexc as mx
from tests.fixtures import spot as fx
from tests.helpers import run
from tests.rest_helpers import Wire


if TYPE_CHECKING:
    from votli.core.values import Row


END = 1_800_000_000_000
DAY = 86_400_000
START = END - 7 * DAY


@pytest.fixture(autouse=True)
def freeze(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(records, 'time', SimpleNamespace(time_ns=lambda: END * 1_000_000))
    monkeypatch.setattr(records, 'sleep', AsyncMock())
    monkeypatch.setattr('votli.exchanges.okx.spot.sleep', AsyncMock())
    monkeypatch.setattr('votli.exchanges.bybit.spot.sleep', AsyncMock())


def command(venue: str) -> str:
    return fx.prefix(venue) + 'trade get-order-history --symbol ' + fx.SYMBOLS[venue]


def private(monkeypatch: pytest.MonkeyPatch, venue: str) -> Wire:
    api = Wire(monkeypatch, venue, fx.ORIGINS[venue])
    api.login()
    return api


def okx(oid: int) -> Row:
    return fx.record('okx') | {
        'ordId': str(oid),
        'side': 'buy',
        'state': 'canceled',
        'cTime': str(START + oid),
        'tgtCcy': 'quote_ccy',
        'ordType': 'market',
        'sz': '10',
        'accFillSz': '0.2',
        'secret': 'sensitive',
    }


def test_okx_cursor_export(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    api = private(monkeypatch, 'okx')
    api.reply(fx.okx(*(okx(i) for i in range(101, 1, -1))), fx.okx(okx(1)))
    assert run(command('okx') + ' --export-dir .', '') == 0
    info = json.loads(capsys.readouterr().out)
    assert info['count'] == 101
    assert 'data' not in info
    path = Path(info['file'])
    assert path.stat().st_mode & 0o777 == 0o600
    report = json.loads(path.read_text())
    assert report['source'] == '/api/v5/trade/orders-history'
    assert report['scope'] == 'completed'
    assert 'two hours' in report['warning']
    assert report['kind'] == 'orders'
    assert report['product'] == 'spot'
    assert 'sensitive' not in str(report)
    record = report['data'][0]
    assert record['ordId'] == '101'
    assert record['quantityUnit'] == 'quote'
    assert record['state'] == 'canceled'
    assert record['accFillSz'] == '0.2'
    assert record['fillUnit'] == 'base'
    assert api.params(1)['after'] == ['2']
    assert api.params(1)['instType'] == ['SPOT']
    assert api.params(0)['end'] == [str(END - 1)]


def test_binance_daily_split(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    api = private(monkeypatch, 'binance')
    data = fx.record('binance') | {
        'time': START,
        'type': 'MARKET',
        'origQuoteOrderQty': '0.1',
        'origQty': '0',
        'executedQty': '2',
        'status': 'FILLED',
        'note': 'sensitive',
    }
    left = [data | {'orderId': i} for i in range(1, 501)]
    right = [data | {'orderId': i, 'time': START + DAY // 2} for i in range(501, 1001)]
    api.reply(
        left + right,
        left,
        right,
        [],
        [],
        [],
        [],
        [],
        [fx.record('binance') | {'orderId': 1001, 'time': END - 1}],
    )
    assert run(command('binance'), '') == 0
    report = json.loads(capsys.readouterr().out)
    assert report['scope'] == 'all'
    assert report['count'] == 1001
    assert report['data'][0]['state'] == 'live'
    assert report['data'][0]['quantityUnit'] == 'base'
    assert report['data'][1]['fillUnit'] == 'base'
    assert report['data'][1]['quantityUnit'] == 'quote'
    assert report['data'][1]['sz'] == '0.1'
    assert 'sensitive' not in str(report)
    assert all(m == 'GET' and urlsplit(u).path == '/api/v3/allOrders' for m, u, _, _ in api.calls)
    assert api.params(1)['endTime'] == [str(START + DAY // 2 - 1)]
    assert api.params(2)['startTime'] == [str(START + DAY // 2)]
    assert api.params(-1)['endTime'] == [str(END - 1)]


def bybit(*items: Row, cursor: str = '') -> Row:
    return fx.bybit({'category': 'spot', 'list': list(items), 'nextPageCursor': cursor})


def test_bybit_cash_cursor(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    api = private(monkeypatch, 'bybit')
    data = fx.record('bybit') | {'createdTime': str(START), 'note': 'sensitive'}
    api.reply(
        bybit(data | {'isLeverage': '1'}, cursor='a%2Bb%3D'),
        bybit(data),
        bybit(data | {'orderId': '456', 'orderStatus': 'Cancelled', 'createdTime': str(END - 1)}),
    )
    assert run(command('bybit'), '') == 0
    report = json.loads(capsys.readouterr().out)
    assert report['excluded'] == 1
    assert report['count'] == 2
    assert report['data'][0]['state'] == 'canceled'
    assert report['windowField'] == 'createdTime'
    assert 'sensitive' not in str(report)
    assert api.params(1)['cursor'] == ['a+b=']
    assert api.params(1)['orderFilter'] == ['Order']
    assert api.params(1)['category'] == ['spot']


@pytest.mark.parametrize(
    ('venue', 'page'),
    [
        ('okx', fx.okx(okx(1) | {'tdMode': 'cross'})),
        ('okx', fx.okx(okx(1) | {'state': 'live'})),
        ('okx', fx.okx(okx(1) | {'cTime': str(END)})),
        ('okx', fx.okx(okx(1), okx(2))),
        ('binance', [fx.record('binance') | {'time': START, 'symbol': 'OTHER'}]),
        ('binance', [fx.record('binance') | {'time': START, 'executedQty': '0.6'}]),
        ('binance', [fx.record('binance') | {'time': START}] * 2),
        ('bybit', bybit(fx.record('bybit') | {'createdTime': str(END - 1), 'isLeverage': '?'})),
        ('bybit', bybit(fx.record('bybit') | {'createdTime': str(END - 1), 'orderStatus': '?'})),
        ('bybit', bybit(cursor='loop')),
    ],
)
def test_refuse_uncertain_page(monkeypatch: pytest.MonkeyPatch, venue: str, page: object) -> None:
    api = private(monkeypatch, venue)
    api.reply(page, page)
    assert run(command(venue) + ' --export-dir .', '') == 1
    assert not list(Path().glob('*.json'))


def test_order_history_python(monkeypatch: pytest.MonkeyPatch) -> None:
    api = private(monkeypatch, 'okx')
    monkeypatch.setattr(sys.stdin, 'isatty', lambda: False)
    assert run(command('okx'), '') != 0
    assert not api.calls
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        monkeypatch.setattr(stream, 'isatty', lambda: True)
    api.reply(fx.okx(okx(2)))

    async def check() -> None:
        async with create_exchange('okx', product='spot') as exchange:
            result = await exchange.trade.get_order_history(
                symbol='BTC-USDT', start_time=START + 2, end_time=START + 3
            )
            assert result.final['startMs'] == START + 2
            assert result.final['endMs'] == START + 3
            assert result.final['count'] == 1
            assert result.final['windowField'] == 'cTime'

    asyncio.run(check())


def bitget(oid: int) -> Row:
    return fx.record('bitget') | {
        'orderId': str(oid),
        'cTime': str(START + oid),
        'tpslType': 'normal',
        'status': 'filled',
        'orderType': 'market',
        'size': '0.1',
        'baseVolume': '0.2',
        'userId': 'sensitive',
    }


def test_bitget_order_ids(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    api = private(monkeypatch, 'bitget')
    api.reply(
        fx.bitget([bitget(i) for i in range(2, 102)]), fx.bitget([bitget(1) | {'side': 'sell'}])
    )
    assert run(command('bitget'), '') == 0
    report = json.loads(capsys.readouterr().out)
    assert report['count'] == 101
    assert report['data'][0]['quantityUnit'] == 'quote'
    assert report['data'][-1]['quantityUnit'] is None
    assert 'sensitive' not in str(report)
    assert api.params(1)['idLessThan'] == ['2']
    assert api.params(1)['tpslType'] == ['normal']
    assert urlsplit(api.calls[0][1]).path == '/api/v2/spot/trade/history-orders'


def ku_order(oid: int) -> Row:
    return ku.SO | {
        'id': 'A' + str(oid),
        'cancelExist': True,
        'active': False,
        'tradeType': 'TRADE',
        'type': 'market',
        'size': '0',
        'funds': '12',
        'dealSize': '0.1',
        'createdAt': START - 1000,
        'lastUpdatedAt': START + oid,
        'remark': 'sensitive',
    }


KU_ORDERS = ku.S + 'trade get-order-history --symbol BTC-USDT'
MX_ORDERS = mx.S + 'trade get-order-history --symbol BTCUSDT'


def test_kucoin_done_cursor(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    api = Wire(monkeypatch, 'kucoin', 'api.kucoin.com')
    api.login()
    api.reply(
        ku.good({'items': [ku_order(i) for i in range(101, 1, -1)], 'lastId': 51234}),
        ku.good({'items': [ku_order(1)]}),
    )
    assert run(KU_ORDERS, '') == 0
    report = json.loads(capsys.readouterr().out)
    assert report['count'] == 101
    assert report['windowField'] == 'lastUpdatedAt'
    assert report['data'][0]['state'] == 'canceled'
    assert report['data'][0]['quantityUnit'] == 'quote'
    assert report['data'][0]['sz'] == '12'
    assert report['data'][0]['accFillSz'] == '0.1'
    assert 'two days' in report['warning']
    assert 'sensitive' not in str(report)
    assert api.params(1)['lastId'] == ['51234']
    assert api.params(1)['endAt'] == [str(END - 1)]
    assert urlsplit(api.calls[0][1]).path == '/api/v1/hf/orders/done'


def test_mexc_quotes(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    api = Wire(monkeypatch, 'mexc', 'api.mexc.com')
    api.login()
    api.reply(
        [
            mx.SO
            | {
                'time': START,
                'origQty': '0',
                'type': 'MARKET',
                'origQuoteOrderQty': '2',
                'status': 'PARTIALLY_CANCELED',
                'executedQty': '0.02',
                'comment': 'sensitive',
            }
        ]
    )
    assert run(MX_ORDERS, '') == 0
    report = json.loads(capsys.readouterr().out)
    item = report['data'][0]
    assert item['quantityUnit'] == 'quote'
    assert item['sz'] == '2'
    assert item['fillUnit'] == 'base'
    assert item['state'] == 'canceled'
    assert 'sensitive' not in str(report)
    assert urlsplit(api.calls[0][1]).path == '/api/v3/allOrders'
    assert api.params()['startTime'] == [str(START)]
    assert api.params()['endTime'] == [str(END - 1)]


@pytest.mark.parametrize(
    ('venue', 'host', 'cmd', 'page'),
    [
        ('mexc', 'api.mexc.com', MX_ORDERS, [mx.SO | {'time': END}]),
        ('mexc', 'api.mexc.com', MX_ORDERS, [mx.SO | {'time': START, 'symbol': 'ETHUSDT'}]),
        (
            'bitget',
            'api.bitget.com',
            command('bitget'),
            fx.bitget([bitget(1) | {'tpslType': 'tpsl'}]),
        ),
        ('bitget', 'api.bitget.com', command('bitget'), fx.bitget([bitget(1)] * 100)),
        (
            'kucoin',
            'api.kucoin.com',
            KU_ORDERS,
            ku.good({'items': [ku_order(1) | {'tradeType': 'MARGIN_TRADE'}]}),
        ),
        (
            'kucoin',
            'api.kucoin.com',
            KU_ORDERS,
            ku.good({'items': [ku_order(1) | {'active': True}]}),
        ),
        (
            'kucoin',
            'api.kucoin.com',
            KU_ORDERS,
            ku.good({'items': [ku_order(i) for i in range(1, 101)], 'lastId': 'A1'}),
        ),
    ],
)
def test_foreign_and_invalid(
    monkeypatch: pytest.MonkeyPatch, venue: str, host: str, cmd: str, page: object
) -> None:
    api = Wire(monkeypatch, venue, host)
    api.login()
    api.reply(page)
    assert run(cmd + ' --export-dir .', '') == 1
    assert not list(Path().glob('*.json'))


def gate_order(i: int) -> Row:
    return fx.record('gate') | {
        'id': str(i),
        'status': 'closed',
        'finish_as': 'ioc',
        'filled_amount': '0.2',
        'create_time_ms': START - 1000,
        'update_time_ms': END - i,
        'user': 'sensitive',
    }


def test_gate_finished(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    api = private(monkeypatch, 'gate')
    api.reply(
        [gate_order(i) for i in range(1, 101)],
        [
            gate_order(101)
            | {
                'finish_as': 'filled',
                'filled_amount': '0.5',
                'update_time_ms': str(START) + '.458',
            },
            gate_order(102) | {'update_time_ms': END},
        ],
    )
    assert run(command('gate'), '') == 0
    report = json.loads(capsys.readouterr().out)
    assert report['count'] == 101
    assert report['scope'] == 'finished'
    assert 'sensitive' not in str(report)
    assert report['sourceWindow'] == 'order_end_time'
    assert report['data'][0]['state'] == 'canceled'
    assert report['data'][0]['accFillSz'] == '0.2'
    assert report['data'][-1]['state'] == 'filled'
    assert report['data'][-1]['endedMs'] == START
    assert api.params(1)['page'] == ['2']
    assert api.params(1)['account'] == ['spot']
    assert api.params(1)['status'] == ['finished']
    assert api.params(1)['currency_pair'] == ['BTC_USDT']
    assert api.params(1)['from'] == [str(START // 1000)]


HT_ORDERS = ht.S + 'trade get-order-history --symbol BTCUSDT'


def ht_order(i: int) -> Row:
    return ht.SO | {
        'id': i,
        'type': 'buy-market',
        'state': 'partial-canceled',
        'amount': '1',
        'field-amount': '3.25',
        'created-at': START + i,
        'user-id': 'sensitive',
    }


def test_htx_sliced_orders(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    api = Wire(monkeypatch, 'htx', 'api.huobi.pro')
    api.login()
    block = [ht_order(i) for i in range(101, 1, -1)]
    api.reply(
        ht.ok([ht.ACCOUNT]),
        ht.ok(block),
        ht.ok([block[-1], ht_order(1)]),
        ht.ok([]),
        ht.ok([]),
        ht.ok([]),
        ht.ok([ht_order(102) | {'account-id': 999, 'created-at': END - 1}]),
    )
    assert run(HT_ORDERS, '') == 0
    report = json.loads(capsys.readouterr().out)
    assert report['count'] == 101
    assert report['excluded'] == 1
    assert 'sensitive' not in str(report)
    assert 'account-id' not in str(report)
    assert report['data'][0]['quantityUnit'] == 'quote'
    assert report['data'][0]['state'] == 'canceled'
    assert report['data'][0]['accFillSz'] == '3.25'
    assert api.params(2)['from'] == ['2']
    assert api.params(2)['direct'] == ['next']
    cut = END - 2 * 3_600_000
    for i, day in enumerate([0, 0, 2, 4, 6], 1):
        assert urlsplit(api.calls[i][1]).path == '/v1/order/orders'
        assert api.params(i)['states'] == ['filled,partial-canceled']
        assert api.params(i)['size'] == ['100']
        assert api.params(i)['start-time'] == [str(START + day * DAY)]
        assert api.params(i)['end-time'] == [str(min(cut, START + (day + 2) * DAY) - 1)]
    assert api.params()['states'] == ['filled,partial-canceled,canceled']
    assert api.params()['start-time'] == [str(cut)]
    assert api.params()['end-time'] == [str(END - 1)]


@pytest.mark.parametrize(
    'page',
    [
        [gate_order(1) | {'account': 'margin'}],
        [gate_order(1) | {'status': 'open'}],
        [gate_order(1) | {'finish_as': 'unknown'}],
        [gate_order(1)] * 2,
        [gate_order(1) | {'currency_pair': 'OTHER'}],
        [gate_order(1) | {'update_time_ms': END + 1000}],
    ],
)
def test_invalid_gate_closed(monkeypatch: pytest.MonkeyPatch, page: list[Row]) -> None:
    api = private(monkeypatch, 'gate')
    api.reply(page)
    assert run(command('gate') + ' --export-dir .', '') == 1
    assert not list(Path().glob('*.json'))


@pytest.mark.parametrize(
    'changes',
    [{'state': 'submitted'}, {'symbol': 'other'}, {'account-id': None}, {'created-at': END - 1}],
)
def test_invalid_htx_closed(monkeypatch: pytest.MonkeyPatch, changes: Row) -> None:
    api = Wire(monkeypatch, 'htx', 'api.huobi.pro')
    api.login()
    api.reply(ht.ok([ht.ACCOUNT]), ht.ok([ht_order(1) | changes]))
    assert run(HT_ORDERS + ' --export-dir .', '') == 1
    assert not list(Path().glob('*.json'))
