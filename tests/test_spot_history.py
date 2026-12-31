"""Synthetic, paged cash execution archives. All REST requests are intercepted."""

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
    monkeypatch.setattr('votli.cex.okx.spot.sleep', AsyncMock())


def command(venue: str) -> str:
    return fx.prefix(venue) + 'trade get-fill-history --symbol ' + fx.SYMBOLS[venue]


def private(monkeypatch: pytest.MonkeyPatch, venue: str) -> Wire:
    api = Wire(monkeypatch, venue, fx.ORIGINS[venue])
    api.login()
    return api


def okx_fill(bill: int) -> Row:
    return {
        'instType': 'SPOT',
        'instId': 'BTC-USDT',
        'side': 'buy',
        'fee': '-0.001',
        'feeCcy': 'BTC',
        'billId': str(bill),
        'tradeId': str(bill + 300),
        'ordId': '42',
        'fillPx': '100',
        'fillSz': '0.1',
        'ts': str(END - 1),
        'fillTime': str(END - 3),
        'debug': 'sensitive',
    }


def test_okx_export(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    api = private(monkeypatch, 'okx')
    api.reply(
        fx.okx(*(okx_fill(i) for i in range(101, 1, -1))), fx.okx(okx_fill(1) | {'ts': str(START)})
    )
    assert run(command('okx') + ' --export-dir .', '') == 0
    info = json.loads(capsys.readouterr().out)
    assert 'data' not in info
    assert info['count'] == 101
    assert info['startMs'] == START
    assert info['endMs'] == END
    path = Path(info['file'])
    assert path.stat().st_mode & 0o777 == 0o600
    content = path.read_text()
    assert 'sensitive' not in content
    report = json.loads(content)
    assert report['kind'] == 'fills'
    assert report['instId'] == 'BTC-USDT'
    assert report['product'] == 'spot'
    assert report['venue'] == 'okx'
    assert report['source'] == '/api/v5/trade/fills-history'
    assert len(report['data']) == 101
    row = report['data'][0]
    assert row['tradeId'] == '401'
    assert row['ordId'] == '42'
    assert row['billId'] == '101'
    assert row['fee'] == '-0.001'
    assert row['feeCcy'] == 'BTC'
    assert row['ts'] == str(END - 1)
    assert row['fillTime'] == str(END - 3)
    assert row['quantityUnit'] == 'base'
    assert row['sz'] == '0.1'
    assert len(api.calls) == 2
    query = {
        'instType': ['SPOT'],
        'instId': ['BTC-USDT'],
        'begin': [str(START)],
        'end': [str(END - 1)],
        'limit': ['100'],
    }
    assert api.params(0) == query
    assert api.params(1) == query | {'after': ['2']}
    for method, url, headers, _ in api.calls:
        assert method == 'GET'
        assert urlsplit(url).path == report['source']
        assert 'OK-ACCESS-SIGN' in headers


@pytest.mark.parametrize(
    'bad',
    [
        {'instType': 'MARGIN'},
        {'tdMode': 'cross'},
        {'instId': 'ETH-USDT'},
        {'billId': 'invalid'},
        {'tradeId': ''},
        {'ts': str(END)},
        {'ts': str(START - 1)},
        {'ts': None},
        {'fillTime': 'unknown'},
        {'fee': 'unknown'},
        {'feeCcy': ''},
        {'side': 'unknown'},
        {'fillSz': '0'},
        {'ordId': '0'},
    ],
)
def test_okx_rejects_malformed(monkeypatch: pytest.MonkeyPatch, bad: Row) -> None:
    api = private(monkeypatch, 'okx')
    api.reply(fx.okx(okx_fill(1) | bad))
    assert run(command('okx') + ' --export-dir .', '') == 1
    assert len(api.calls) == 1
    assert not list(Path.cwd().glob('vt-*.json'))


@pytest.mark.parametrize('case', ['cursor', 'duplicate', 'oversized'])
def test_okx_rejects_partial(monkeypatch: pytest.MonkeyPatch, case: str) -> None:
    api = private(monkeypatch, 'okx')
    first = [okx_fill(i) for i in range(101, 1, -1)]
    if case == 'oversized':
        api.reply(fx.okx(*first, okx_fill(1)))
    else:
        last = (
            okx_fill(2) | {'tradeId': '301'}
            if case == 'cursor'
            else okx_fill(1) | {'tradeId': '401'}
        )
        api.reply(fx.okx(*first), fx.okx(last))
    assert run(command('okx') + ' --export-dir .', '') == 1
    assert not list(Path.cwd().glob('vt-*.json'))


def test_okx_execution_order(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    api = private(monkeypatch, 'okx')
    api.reply(
        fx.okx(
            okx_fill(2) | {'fillTime': str(START - 1)},
            okx_fill(1) | {'ts': str(END - 2), 'fee': '0.02'},
        )
    )
    assert run(command('okx'), '') == 0
    report = json.loads(capsys.readouterr().out)
    assert report['windowField'] == 'ts'
    assert [r['billId'] for r in report['data']] == ['1', '2']
    assert report['data'][0]['fee'] == '0.02'


def test_empty_api_and_private_guards(monkeypatch: pytest.MonkeyPatch) -> None:
    api = private(monkeypatch, 'okx')
    with pytest.raises(SystemExit):
        run(command('okx'), '--submit')
    monkeypatch.setattr(sys.stdin, 'isatty', lambda: False)
    assert run(command('okx'), '') != 0
    assert not api.calls
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        monkeypatch.setattr(stream, 'isatty', lambda: True)
    api.reply(fx.okx())

    async def check() -> None:
        async with create_exchange('okx', product='spot') as ex:
            result = await ex.trade.get_fill_history(symbol='BTC-USDT')
            assert result.final['count'] == 0
            assert result.final['data'] == []

    asyncio.run(check())
    assert len(api.calls) == 1
