"""Binance signed order windows, cancellation retention and fail-closed pagination."""

import asyncio
import json
import sys
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from votli import Binance
from votli.cex import order_history
from votli.cex.binance import history

from tests.binance_fixtures import ORDER, STAMP
from tests.helpers import run
from tests.public import HOSTS
from tests.rest_helpers import Wire


END = STAMP + 1
START = END - 7 * 86_400_000
COMMAND = '--venue binance trade get-order-history --symbol BTCUSDT'
ACTIVE = ORDER | {'time': STAMP, 'debug': 'DO_NOT_EXPORT'}
CANCELED = ACTIVE | {'orderId': 122, 'time': START, 'status': 'CANCELED', 'executedQty': '0.002'}


@pytest.fixture
def binance(monkeypatch: pytest.MonkeyPatch) -> Wire:
    api = Wire(monkeypatch, 'binance', HOSTS['binance'])
    api.login()
    monkeypatch.setattr(order_history.time, 'time_ns', lambda: END * 1_000_000)
    monkeypatch.setattr(history, 'PAGE', 2)
    monkeypatch.setattr(history, 'sleep', AsyncMock())
    return api


def test_split_window(binance: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    binance.reply([ACTIVE, CANCELED], [CANCELED], [ACTIVE])
    assert run(COMMAND + ' --export-dir .', '') == 0
    output = json.loads(capsys.readouterr().out)
    export = Path(output['file'])
    assert 'DO_NOT_EXPORT' not in export.read_text()
    report = json.loads(export.read_text())
    assert report['action'] == 'get_order_history'
    assert report['source'] == '/fapi/v1/allOrders'
    assert report['scope'] == 'active_and_closed'
    assert report['kind'] == 'orders'
    assert report['quantityUnit'] == 'base'
    assert report['warning']
    assert (report['startMs'], report['endMs']) == (START, END)
    assert report['count'] == 2
    assert [(v['ordId'], v['state'], v['accFillSz']) for v in report['data']] == [
        ('123', 'live', '0'),
        ('122', 'canceled', '0.002'),
    ]
    assert report['data'][1]['nativeState'] == 'CANCELED'
    middle = (START + END - 1) // 2
    for i, (lo, hi) in enumerate([(START, END - 1), (START, middle), (middle + 1, END - 1)]):
        method, url, headers, _ = binance.calls[i]
        assert method == 'GET'
        assert '/fapi/v1/allOrders?' in url
        assert 'X-MBX-APIKEY' in headers
        params = binance.params(i)
        assert params['symbol'] == ['BTCUSDT']
        assert params['startTime'] == [str(lo)]
        assert params['endTime'] == [str(hi)]
        assert params['limit'] == ['2']


def test_empty(binance: Wire, monkeypatch: pytest.MonkeyPatch) -> None:
    for stream in (sys.stdout, sys.stderr):
        monkeypatch.setattr(stream, 'isatty', lambda: True)
    binance.reply([])

    async def check() -> None:
        async with Binance() as exchange:
            result = await exchange.trade.get_order_history(symbol='BTCUSDT')
        assert result.code == 0
        assert result.final['count'] == 0
        assert result.final['data'] == []
        assert result.final['warning']

    asyncio.run(check())


@pytest.mark.parametrize(
    'changes',
    [
        {'symbol': 'ETHUSDT'},
        {'orderId': 0},
        {'status': 'FILLED'},
        {'status': 'PARTIALLY_FILLED'},
        {'executedQty': '0.004'},
        {'time': START - 1},
        {'time': END},
        {'updateTime': STAMP - 1},
    ],
)
def test_invalid_order(binance: Wire, changes: dict[str, object]) -> None:
    binance.reply([ACTIVE | changes])
    assert run(COMMAND + ' --export-dir .', '') == 1
    assert not list(Path('.').glob('vt-*.json'))


def test_changed_order(binance: Wire) -> None:
    binance.reply([ACTIVE, CANCELED], [CANCELED], [ACTIVE | {'status': 'EXPIRED'}])
    assert run(COMMAND + ' --export-dir .', '') == 1
    assert not list(Path('.').glob('vt-*.json'))


@pytest.mark.parametrize(
    ('status', 'done', 'state'),
    [
        ('FILLED', '0.005', 'filled'),
        ('PARTIALLY_FILLED', '0.001', 'partially_filled'),
        ('EXPIRED', '0', 'expired'),
        ('CANCELED', '0', 'canceled'),
    ],
)
def test_native_state(
    binance: Wire, capsys: pytest.CaptureFixture[str], status: str, done: str, state: str
) -> None:
    binance.reply([ACTIVE | {'status': status, 'executedQty': done}])
    assert run(COMMAND, '') == 0
    result = json.loads(capsys.readouterr().out)
    (entry,) = result['data']
    assert (entry['nativeState'], entry['state']) == (status, state)
    assert entry['cTime'] == str(STAMP)
    assert entry['uTime'] == str(STAMP)
    assert entry['sz'] == '0.005'
    assert entry['accFillSz'] == done
    assert len(binance.calls) == 1


def test_duplicate_order(binance: Wire) -> None:
    binance.reply([ACTIVE, ACTIVE])
    assert run(COMMAND, '') == 1
    assert len(binance.calls) == 1
