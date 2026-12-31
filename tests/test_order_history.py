"""Read-only order archives retain native scope, cancellations and fill quantities."""

import asyncio
import json
import sys
from pathlib import Path

import pytest

from votli import OKX
from votli.cex import order_history
from votli.cex.okx import order_history as history

from tests.helpers import ID, run
from tests.public import HOSTS
from tests.rest_helpers import Wire


END = 1_750_000_000_000
START = END - 7 * 86_400_000
COMMAND = 'trade get-order-history --symbol ANTUSDT'
ORDER = {
    'instType': 'SWAP',
    'instId': ID,
    'ordId': '11',
    'clOrdId': 'client11',
    'side': 'buy',
    'posSide': 'long',
    'tdMode': 'cross',
    'ordType': 'limit',
    'px': '10',
    'sz': '2',
    'accFillSz': '1',
    'state': 'canceled',
    'cTime': str(START),
    'uTime': str(END - 1),
    'debug': 'DO_NOT_EXPORT',
}


@pytest.fixture
def okx(monkeypatch: pytest.MonkeyPatch) -> Wire:
    api = Wire(monkeypatch, 'okx', HOSTS['okx'])
    api.login()
    monkeypatch.setattr(order_history.time, 'time_ns', lambda: END * 1_000_000)
    monkeypatch.setattr(history, 'PAGE', 2)
    return api


def test_okx_completed(okx: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    filled = ORDER | {
        'ordId': '12',
        'state': 'filled',
        'cTime': str(END - 1),
        'accFillSz': '2',
        'algoId': '100',
        'ordType': 'rpi',
    }
    okx.reply(
        {'code': '0', 'data': [filled, ORDER]},
        {'code': '0', 'data': [ORDER | {'ordId': '10', 'accFillSz': '0'}]},
    )
    assert run(COMMAND + ' --export-dir .', '') == 0
    output = json.loads(capsys.readouterr().out)
    assert output['action'] == 'get_order_history'
    assert output['count'] == 3
    assert 'data' not in output
    export = Path(output['file'])
    assert export.stat().st_mode & 0o777 == 0o600
    assert 'DO_NOT_EXPORT' not in export.read_text()
    report = json.loads(export.read_text())
    assert report['source'] == '/api/v5/trade/orders-history'
    assert report['scope'] == 'completed'
    assert report['kind'] == 'orders'
    assert report['quantityUnit'] == 'contract'
    assert report['warning']
    assert (report['startMs'], report['endMs']) == (START, END)
    assert report['data'][0]['algoId'] == '100'
    assert report['data'][0]['ordType'] == 'rpi'
    assert [(v['ordId'], v['state'], v['accFillSz']) for v in report['data']] == [
        ('12', 'filled', '2'),
        ('11', 'canceled', '1'),
        ('10', 'canceled', '0'),
    ]
    assert len(okx.calls) == 2
    assert all(method == 'GET' and '/trade/orders-history?' in url for method, url, *_ in okx.calls)
    assert okx.params(0) == {
        'instId': [ID],
        'instType': ['SWAP'],
        'begin': [str(START)],
        'end': [str(END - 1)],
        'limit': ['2'],
    }
    assert okx.params(1) == okx.params(0) | {'after': ['11']}


def test_empty_python(okx: Wire, monkeypatch: pytest.MonkeyPatch) -> None:
    for stream in (sys.stdout, sys.stderr):
        monkeypatch.setattr(stream, 'isatty', lambda: True)
    okx.reply({'code': '0', 'data': []})

    async def check() -> None:
        async with OKX() as exchange:
            result = await exchange.trade.get_order_history(symbol=ID)
        assert result.code == 0
        assert result.final['data'] == []
        assert result.final['count'] == 0
        assert result.final['instId'] == ID
        assert result.final['warning']

    asyncio.run(check())


@pytest.mark.parametrize(
    'changes',
    [
        {'instId': 'BTC-USDT-SWAP'},
        {'instType': 'SPOT'},
        {'instType': ''},
        {'tdMode': 'cash'},
        {'ordId': '0'},
        {'state': 'live'},
        {'ordType': 'buy'},
        {'state': 'filled'},
        {'accFillSz': '3'},
        {'cTime': str(END), 'uTime': str(END)},
        {'cTime': str(START - 1)},
        {'uTime': str(START - 1)},
        {'uTime': ''},
    ],
)
def test_bad_order(okx: Wire, changes: dict[str, str]) -> None:
    okx.reply({'code': '0', 'data': [ORDER | changes]})
    assert run(COMMAND + ' --export-dir .', '') == 1
    assert not list(Path('.').glob('vt-*.json'))


def test_repeated_page(okx: Wire) -> None:
    page = {'code': '0', 'data': [ORDER, ORDER | {'ordId': '10'}]}
    okx.reply(page, page)
    assert run(COMMAND + ' --export-dir .', '') == 1
    assert not list(Path('.').glob('vt-*.json'))


def test_window_page_ceiling(okx: Wire, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(history, 'MAX_PAGES', 1)
    okx.reply({'code': '0', 'data': [ORDER, ORDER | {'ordId': '10'}]})
    assert run(COMMAND + ' --export-dir .', '') == 1
    assert not list(Path('.').glob('vt-*.json'))


def test_reject_unknown_scope(okx: Wire) -> None:
    for cmd in (
        '--venue gate trade get-order-history --symbol BTC_USDT',
        '--product spot trade get-order-history --symbol BTC-USDT',
        '--product coin_perpetual trade get-order-history --symbol BTC-USD-SWAP',
    ):
        assert run(cmd, '') == 3
    with pytest.raises(SystemExit) as exc:
        run(COMMAND, '--submit')
    assert exc.value.code == 2
    assert not okx.calls
