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
from votli.products.spot import records

from tests.fixtures import htx as ht
from tests.fixtures import kucoin as ku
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
    monkeypatch.setattr('votli.exchanges.okx.spot.sleep', AsyncMock())
    monkeypatch.setattr(records, 'sleep', AsyncMock())
    monkeypatch.setattr('votli.exchanges.bybit.spot.sleep', AsyncMock())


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


def binance_fill(trade: int, stamp: int) -> Row:
    return {
        'symbol': 'BTCUSDT',
        'id': trade,
        'orderId': 123,
        'isBuyer': False,
        'time': stamp,
        'price': '100',
        'qty': '0.1',
        'quoteQty': '10',
        'commission': '0.0001',
        'commissionAsset': 'BNB',
        'account': 'sensitive',
    }


def test_binance_split(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    api = private(monkeypatch, 'binance')
    left = [binance_fill(i, START) for i in range(500)]
    right = [binance_fill(i, START + DAY // 2) for i in range(500, 1000)]
    later = binance_fill(1000, END - 1)
    api.reply(left + right, left, right, [], [], [], [], [], [later])
    assert run(command('binance'), '') == 0
    content = capsys.readouterr().out
    assert 'sensitive' not in content
    report = json.loads(content)
    assert report['count'] == 1001
    assert report['source'] == '/api/v3/myTrades'
    assert report['venue'] == 'binance'
    assert report['product'] == 'spot'
    row = report['data'][0]
    assert row['tradeId'] == '1000'
    assert row['ordId'] == '123'
    assert row['side'] == 'sell'
    assert row['time'] == END - 1
    assert row['quantityUnit'] == 'base'
    assert row['commission'] == '0.0001'
    assert row['commissionAsset'] == 'BNB'
    bounds = [(b, b + DAY) for b in range(START, END, DAY)]
    bounds[1:1] = [(START, START + DAY // 2), (START + DAY // 2, START + DAY)]
    assert len(api.calls) == len(bounds)
    for idx, (start, stop) in enumerate(bounds):
        method, url, _, _ = api.calls[idx]
        assert method == 'GET'
        assert urlsplit(url).path == report['source']
        params = api.params(idx)
        assert params['symbol'] == ['BTCUSDT']
        assert params['limit'] == ['1000']
        assert params['startTime'] == [str(start)]
        assert params['endTime'] == [str(stop - 1)]
        assert 'fromId' not in params
        assert 'signature' in params


@pytest.mark.parametrize(
    'case',
    [
        'symbol',
        'duplicate',
        'wrong-day',
        'side',
        'changed',
        'oversized',
        'id',
        'fee',
        'currency',
        'same-page',
    ],
)
def test_binance_partial(monkeypatch: pytest.MonkeyPatch, case: str) -> None:
    api = private(monkeypatch, 'binance')
    item = binance_fill(1, START)
    if case == 'changed':
        api.reply([binance_fill(i, START) for i in range(1000)], [item], [])
    elif case == 'same-page':
        api.reply([item, item])
    elif case == 'oversized':
        api.reply([binance_fill(i, START) for i in range(1001)])
    elif case == 'duplicate':
        api.reply([item], [binance_fill(1, START + DAY)])
    else:
        patch = {
            'symbol': {'symbol': 'ETHUSDT'},
            'side': {'isBuyer': 0},
            'id': {'id': False},
            'fee': {'commission': 'invalid'},
            'currency': {'commissionAsset': ''},
            'wrong-day': {'time': START + DAY},
        }
        api.reply([item | patch[case]])
    assert run(command('binance') + ' --export-dir .', '') == 1
    assert not list(Path.cwd().glob('vt-*.json'))


def test_single_millisecond_saturation() -> None:
    archive = records.FillHistory('BTCUSDT', '/api/v3/myTrades', 'time')
    archive.start = archive.end - 1
    data = [records.my_trade(binance_fill(1, archive.start), archive.symbol)]
    with pytest.raises(ValueError, match='millisecond'):
        asyncio.run(archive.partition(AsyncMock(return_value=data), width=DAY, limit=1))


def bybit_fill(key: str) -> Row:
    return {
        'symbol': 'BTCUSDT',
        'orderId': 'order-1',
        'side': 'Buy',
        'execId': key,
        'execTime': str(START),
        'execFee': '0.001',
        'feeCurrency': 'BTC',
        'execPrice': '200',
        'execQty': '0.5',
        'execType': 'Trade',
        'debug': 'sensitive',
    }


def bybit_page(*entries: Row, cursor: str = '', category: str = 'spot') -> Row:
    return fx.bybit({'category': category, 'list': list(entries), 'nextPageCursor': cursor})


def test_bybit_cursors(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    api = private(monkeypatch, 'bybit')
    api.reply(bybit_page(bybit_fill('a'), cursor='next%3A1%2B2'), bybit_page(bybit_fill('b')))
    assert run(command('bybit'), '') == 0
    report = json.loads(capsys.readouterr().out)
    assert report['fundingModeVerified'] is False
    assert 'isLeverage' in report['warning']
    assert report['source'] == '/v5/execution/list'
    assert report['count'] == 2
    assert report['windowField'] == 'execTime'
    assert [f['tradeId'] for f in report['data']] == ['a', 'b']
    for f in report['data']:
        assert f['ordId'] == 'order-1'
        assert f['feeCurrency'] == 'BTC'
        assert f['execFee'] == '0.001'
        assert f['quantityUnit'] == 'base'
        assert 'debug' not in f
    assert len(api.calls) == 2
    query = {
        'category': ['spot'],
        'symbol': ['BTCUSDT'],
        'startTime': [str(START)],
        'endTime': [str(END - 1)],
        'limit': ['100'],
    }
    assert api.params(0) == query
    assert api.params(1) == query | {'cursor': ['next:1+2']}
    for method, url, headers, _ in api.calls:
        assert method == 'GET'
        assert urlsplit(url).path == report['source']
        assert 'X-BAPI-SIGN' in headers


@pytest.mark.parametrize(
    'last',
    [
        bybit_page(bybit_fill('a')),
        bybit_page(bybit_fill('b'), category='linear'),
        bybit_page(bybit_fill('b'), cursor='abc:1'),
        bybit_page(bybit_fill('b') | {'symbol': 'ETHUSDT'}),
        bybit_page(bybit_fill('b') | {'feeCurrency': None}),
        bybit_page(bybit_fill('b') | {'execTime': str(END)}),
        bybit_page(bybit_fill('b') | {'execId': ''}),
        bybit_page(*(bybit_fill(str(i)) for i in range(101))),
        fx.bybit({'category': 'spot', 'list': []}),
        TimeoutError(),
    ],
)
def test_bybit_bad_page(monkeypatch: pytest.MonkeyPatch, last: object) -> None:
    api = private(monkeypatch, 'bybit')
    api.reply(bybit_page(bybit_fill('a'), cursor='abc%3A1'), last)
    assert run(command('bybit') + ' --export-dir .', '') == 1
    assert len(api.calls) == 2
    assert not list(Path.cwd().glob('vt-*.json'))


def bit_fill(i: int) -> Row:
    return {
        'symbol': 'BTCUSDT',
        'orderId': '32',
        'tradeId': str(i),
        'size': '0.2',
        'priceAvg': '11',
        'side': 'buy',
        'cTime': str(END - 1),
        'feeDetail': {'feeCoin': 'BTC', 'totalFee': '-0.01', 'note': 'PRIVATE'},
        'userId': 'PRIVATE',
    }


def ku_fill(i: int) -> Row:
    return {
        'symbol': 'BTC-USDT',
        'orderId': 'ab321',
        'tradeId': str(1200 + i),
        'id': i,
        'size': '0.3',
        'price': '11',
        'side': 'sell',
        'createdAt': START,
        'tradeType': 'TRADE',
        'fee': '0.003',
        'feeCurrency': 'USDT',
        'note': 'PRIVATE',
    }


def test_bitget_older(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    api = private(monkeypatch, 'bitget')
    api.reply(
        fx.bitget([bit_fill(i) for i in range(2, 102)]),
        fx.bitget([bit_fill(1) | {'cTime': str(START // 1000)}]),
    )
    assert run(command('bitget'), '') == 0
    raw = capsys.readouterr().out
    assert 'PRIVATE' not in raw
    report = json.loads(raw)
    assert report['count'] == 101
    assert report['data'][-1]['createdMs'] == str(START)
    assert report['data'][0]['feeDetail'] == {'feeCoin': 'BTC', 'totalFee': '-0.01'}
    assert api.params(1)['idLessThan'] == ['2']
    for i in (0, 1):
        assert api.params(i)['startTime'] == [str(START)]
        assert api.params(i)['endTime'] == [str(END - 1)]
        assert '/api/v2/spot/trade/fills?' in api.calls[i][1]


def test_kucoin_hf(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    api = Wire(monkeypatch, 'kucoin', 'api.kucoin.com')
    api.login()
    api.reply(
        ku.good({'items': [ku_fill(i) for i in range(101, 1, -1)], 'lastId': 2}),
        ku.good({'items': [ku_fill(1)], 'lastId': 1}),
    )
    assert run(ku.S + 'trade get-fill-history --symbol BTC-USDT', '') == 0
    out = capsys.readouterr().out
    assert 'PRIVATE' not in out
    result = json.loads(out)
    assert result['count'] == 101
    assert result['data'][-1]['tradeId'] == '1201'
    assert result['data'][-1]['feeCurrency'] == 'USDT'
    assert '/api/v1/hf/fills?' in api.calls[1][1]
    assert api.params(1) == {
        'symbol': ['BTC-USDT'],
        'lastId': ['2'],
        'startAt': [str(START)],
        'endAt': [str(END - 1)],
        'limit': ['100'],
    }


def test_mexc_cash(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    api = Wire(monkeypatch, 'mexc', 'api.mexc.com')
    api.login()
    item = binance_fill(2, START) | {'id': 'f10ab', 'orderId': 'abc123'}
    api.reply([item], [], [], [], [], [], [item | {'id': 'f20bc', 'time': END - 1}])
    assert run('--venue mexc --product spot trade get-fill-history --symbol BTCUSDT', '') == 0
    result = json.loads(capsys.readouterr().out)
    assert result['count'] == 2
    assert result['data'][0]['ordId'] == 'abc123'
    assert result['data'][1]['commissionAsset'] == 'BNB'
    assert all('/api/v3/myTrades?' in c[1] for c in api.calls)
    assert api.params()['endTime'] == [str(END - 1)]
    assert len(api.calls) == 7


@pytest.mark.parametrize('case', ['other', 'stale', 'duplicate', 'overrun', 'missing_cursor'])
def test_spot_cursor_failure(monkeypatch: pytest.MonkeyPatch, case: str) -> None:
    if case == 'missing_cursor':
        api = Wire(monkeypatch, 'kucoin', 'api.kucoin.com')
        api.login()
        api.reply(ku.good({'items': [ku_fill(i) for i in range(100)]}))
        cmd = ku.S + 'trade get-fill-history --symbol BTC-USDT'
    else:
        api = private(monkeypatch, 'bitget')
        records1 = [bit_fill(i) for i in range(2, 102)]
        api.reply(
            fx.bitget(records1),
            fx.bitget(
                [
                    {
                        'other': bit_fill(1) | {'symbol': 'ETHUSDT'},
                        'stale': bit_fill(3),
                        'duplicate': bit_fill(2),
                        'overrun': bit_fill(1) | {'cTime': str(END)},
                    }[case]
                ]
            ),
        )
        cmd = command('bitget')
    assert run(cmd + ' --export-dir .', '') == 1
    assert not list(Path.cwd().glob('vt-*.json'))


def test_kucoin_never_mixes_margin(monkeypatch: pytest.MonkeyPatch) -> None:
    api = Wire(monkeypatch, 'kucoin', 'api.kucoin.com')
    api.login()
    api.reply(ku.good({'items': [ku_fill(1) | {'tradeType': 'MARGIN_TRADE'}]}))
    assert run(ku.S + 'trade get-fill-history --symbol BTC-USDT', '') == 1


def gate_fill(i: int) -> Row:
    return {
        'id': str(i),
        'order_id': '42',
        'currency_pair': 'BTC_USDT',
        'price': '100',
        'amount': '0.1',
        'side': 'sell',
        'fee': '-0.01',
        'fee_currency': 'USDT',
        'create_time_ms': str(END - 1) + '.999',
        'note': 'PRIVATE',
    }


def test_gate_cash_scope(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    api = private(monkeypatch, 'gate')
    api.reply(
        [gate_fill(i) for i in range(1, 1001)],
        [
            gate_fill(1001) | {'account': 'margin'},
            gate_fill(1002) | {'create_time_ms': str(START - 1)},
            gate_fill(1003) | {'account': 'spot'},
        ],
    )
    assert run(command('gate'), '') == 0
    text = capsys.readouterr().out
    assert 'PRIVATE' not in text
    data = json.loads(text)
    assert data['sourceWindow'] == 'order_end_time'
    assert not data['executionCoverageVerified']
    assert not data['fundingModeVerified']
    assert data['count'] == 1001
    assert data['excluded'] == 2
    assert data['data'][0]['create_time_ms'] == str(END - 1) + '.999'
    assert data['data'][0]['fee_currency'] == 'USDT'
    for i in (0, 1):
        assert api.params(i) == {
            'currency_pair': ['BTC_USDT'],
            'limit': ['1000'],
            'from': [str(START // 1000)],
            'to': [str(END // 1000)],
            'page': [str(i + 1)],
        }
        assert '/spot/my_trades?' in api.calls[i][1]


def match(i: int) -> Row:
    return {
        'symbol': 'btcusdt',
        'id': i,
        'trade-id': 9000 + i,
        'order-id': 22,
        'match-id': 8000 + i,
        'type': 'buy-limit',
        'source': 'spot-api',
        'filled-amount': '0.2',
        'price': '100',
        'created-at': START,
        'filled-fees': '0.001',
        'fee-currency': 'btc',
        'user-id': 'PRIVATE',
    }


HTX_FILLS = ht.S + 'trade get-fill-history --symbol BTCUSDT'


def test_htx_records(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    api = Wire(monkeypatch, 'htx', 'api.huobi.pro')
    api.login()
    first = [match(i) | {'source': 'margin-api'} for i in range(1, 501)]
    api.reply(
        ht.ok(first),
        ht.ok([first[-1], match(501)]),
        ht.ok([]),
        ht.ok([]),
        ht.ok([match(502) | {'created-at': END - 1}]),
    )
    assert run(HTX_FILLS, '') == 0
    raw = capsys.readouterr().out
    assert 'PRIVATE' not in raw
    report = json.loads(raw)
    assert report['count'] == 2
    assert report['excluded'] == 500
    assert [i['tradeId'] for i in report['data']] == ['9502', '9501']
    assert report['data'][0]['fee-currency'] == 'btc'
    assert api.params(1)['from'] == ['500']
    assert api.params(1)['direct'] == ['next']
    for i, day in enumerate([0, 0, 2, 4, 6]):
        assert api.params(i)['start-time'] == [str(START + day * DAY)]
        assert api.params(i)['end-time'] == [str(min(END, START + (day + 2) * DAY) - 1)]
        assert api.params(i)['symbol'] == ['btcusdt']


@pytest.mark.parametrize(
    'case', ['duplicate', 'wrong_pair', 'window', 'stale_cursor', 'conflicting']
)
def test_no_partial_export(monkeypatch: pytest.MonkeyPatch, case: str) -> None:
    if case in ('duplicate', 'wrong_pair'):
        api = private(monkeypatch, 'gate')
        api.reply(
            [gate_fill(1), gate_fill(1)]
            if case == 'duplicate'
            else [gate_fill(1) | {'currency_pair': 'ETH_USDT'}]
        )
        cmd = command('gate')
    else:
        api = Wire(monkeypatch, 'htx', 'api.huobi.pro')
        api.login()
        page = [match(i) for i in range(1, 501)]
        api.reply(
            ht.ok(page),
            ht.ok(
                {
                    'window': [match(501) | {'created-at': END - 1}],
                    'stale_cursor': page,
                    'conflicting': [match(500) | {'price': '101'}],
                }[case]
            ),
        )
        cmd = HTX_FILLS
    assert run(cmd + ' --export-dir .', '') == 1
    assert not list(Path.cwd().glob('vt-*.json'))
