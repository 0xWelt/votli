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
from votli.cex.spot import records

from tests import spot_fixtures as fx
from tests.helpers import run
from tests.rest_helpers import Wire


if TYPE_CHECKING:
    from votli.cex.common import Row


END = 1_800_000_000_000
DAY = 86_400_000
START = END - 7 * DAY


@pytest.fixture(autouse=True)
def freeze(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(records, 'time', SimpleNamespace(time_ns=lambda: END * 1_000_000))
    monkeypatch.setattr(records, 'sleep', AsyncMock())
    monkeypatch.setattr('votli.cex.okx.spot.sleep', AsyncMock())
    monkeypatch.setattr('votli.cex.bybit.spot.sleep', AsyncMock())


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
    api.reply(bybit(data | {'isLeverage': '1'}, cursor='a%2Bb%3D'), bybit(data))
    assert run(command('bybit'), '') == 0
    report = json.loads(capsys.readouterr().out)
    assert report['excluded'] == report['count'] == 1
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
            result = await exchange.trade.get_order_history(symbol='BTC-USDT')
            assert result.final['count'] == 1
            assert result.final['windowField'] == 'cTime'

    asyncio.run(check())
