"""KuCoin Classic private, bounded trade history with synthetic pages."""

import asyncio
import json
import sys
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from votli import KuCoin
from votli.exchanges.kucoin import read

from tests.helpers import run
from tests.rest_helpers import Wire
from tests.test_kucoin import MS, SYM, good


COMMAND = f'--venue kucoin trade get-fill-history --symbol {SYM}'
FIRST = MS - 7 * 86_400_000 + 1


@pytest.fixture
def api(monkeypatch: pytest.MonkeyPatch) -> Wire:
    wire = Wire(monkeypatch, 'kucoin', 'api-futures.kucoin.com')
    wire.login()
    monkeypatch.setattr(read.time, 'time_ns', lambda: MS * 1_000_000)
    monkeypatch.setattr(read, 'sleep', AsyncMock())
    return wire


def fill(index: int, stamp: int = MS) -> dict[str, object]:
    return {
        'symbol': SYM,
        'orderId': '7',
        'tradeId': str(index),
        'createdAt': stamp,
        'tradeTime': stamp * 1_000_000 + index,
        'side': 'buy',
        'size': 1,
        'price': '27500.01',
        'fee': '-0.0000411',
        'feeCurrency': 'USDT',
        'debug': 'PRIVATE',
    }


def page(*items: dict[str, object], **changes: object) -> dict[str, object]:
    n = len(items)
    return good(
        {
            'currentPage': 1,
            'pageSize': 50,
            'totalNum': n,
            'totalPage': (n + 49) // 50,
            'items': items,
            **changes,
        }
    )


def first_page() -> dict[str, object]:
    return page(*(fill(i) for i in range(1, 51)), totalNum=51, totalPage=2)


def test_export(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    api.reply(first_page(), page(fill(51, FIRST), currentPage=2, totalNum=51, totalPage=2))
    assert run(COMMAND, '--export-dir .') == 0
    assert len(api.calls) == 2
    for i, (method, url, _, _) in enumerate(api.calls):
        assert method == 'GET'
        assert url.split('?')[0] == 'https://api-futures.kucoin.com/api/v1/fills'
        assert api.params(i) == {
            'symbol': [SYM],
            'startAt': [str(FIRST)],
            'endAt': [str(MS)],
            'currentPage': [str(i + 1)],
            'pageSize': ['50'],
        }
    result = json.loads(capsys.readouterr().out)
    assert result['count'] == 51
    assert 'data' not in result
    content = Path(result['file']).read_text()
    assert 'PRIVATE' not in content
    rows = json.loads(content)['data']
    assert [r['tradeId'] for r in rows] == [str(i) for i in range(1, 52)]
    assert rows[-1] == {k: v for k, v in fill(51, FIRST).items() if k != 'debug'}


def test_empty_history(api: Wire, monkeypatch: pytest.MonkeyPatch) -> None:
    async def empty() -> None:
        async with KuCoin() as client:
            result = await client.trade.get_fill_history(symbol=SYM)
        assert result.code == 0
        assert result.final['instId'] == SYM
        assert result.final['startMs'] == FIRST
        assert result.final['endMs'] == MS + 1
        assert result.final['source'] == '/api/v1/fills'
        assert result.final['kind'] == 'fills'
        assert result.final['quantityUnit'] == 'contract'
        assert result.final['data'] == []
        assert result.final['count'] == 0

    for stream in (sys.stdout, sys.stderr):
        monkeypatch.setattr(stream, 'isatty', lambda: True)
    api.reply(page())
    asyncio.run(empty())


@pytest.mark.parametrize(
    'invalid',
    [
        page(fill(1), currentPage=2),
        page(fill(1), totalPage=0),
        page(fill(1), totalNum=True),
        page(fill(1), totalNum=2),
        page(fill(1), totalNum=10001),
        page(fill(1), pageSize=49),
        page(fill(1, FIRST - 1)),
        page(fill(1, MS + 1)),
        page(fill(1) | {'symbol': 'ETHUSDTM'}),
        page(fill(1) | {'side': 'unknown'}),
        page(fill(1) | {'settleCurrency': 'USDC'}),
        page(fill(1) | {'tradeId': ''}),
        page(fill(1) | {'fee': None}),
    ],
)
def test_invalid_page(api: Wire, invalid: object) -> None:
    api.reply(invalid)
    assert run(COMMAND, '--export-dir .') == 1
    assert not list(Path().glob('vt-*.json'))


@pytest.mark.parametrize(
    'reply',
    [
        page(fill(1), currentPage=2, totalNum=51, totalPage=2),
        page(fill(51), fill(52), currentPage=2, totalNum=52, totalPage=2),
        TimeoutError(),
    ],
)
def test_unstable_archive(api: Wire, reply: object) -> None:
    api.reply(first_page(), reply)
    assert run(COMMAND, '--export-dir .') == 1
    assert len(api.calls) == 2
    assert not list(Path().glob('vt-*.json'))


BILLS = f'--venue kucoin account get-bills --symbol {SYM}'
BILL = {
    'currency': 'USDT',
    'time': MS,
    'type': 'RealisedPNL',
    'offset': 80,
    'fee': -0.125,
    'amount': 1.5,
    'remark': SYM,
    'status': 'Completed',
    'accountEquity': 'private',
}


def ledger(*entries: object, more: object = False) -> dict[str, object]:
    return good({'hasMore': more, 'dataList': list(entries)})


def test_ledger_scope(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    api.reply(
        ledger(BILL | {'offset': 77, 'remark': SYM + '-other'}, BILL, more=True),
        ledger(BILL | {'offset': 76, 'status': 'Pending', 'time': MS - 1}),
        *(ledger() for _ in range(5)),
        ledger(BILL | {'offset': 22, 'time': FIRST, 'type': 'Funding', 'amount': '-1.02'}),
    )
    assert run(BILLS + ' --export-dir .', '') == 0
    result = json.loads(capsys.readouterr().out)
    contents = Path(result['file']).read_text()
    assert '"remark"' not in contents
    assert 'accountEquity' not in contents
    assert '-other' not in contents
    export = json.loads(contents)
    assert (export['startMs'], export['endMs']) == (FIRST, MS + 1)
    assert export['scope'] == 'exact_symbol_remark'
    assert export['symbolCoverageVerified'] is False
    assert export['count'] == 3
    assert export['warning']
    assert [item['offset'] for item in export['data']] == ['80', '76', '22']
    assert export['data'][0]['amount'] == '1.5'
    assert export['data'][0]['fee'] == '-0.125'
    assert export['data'][1]['status'] == 'Pending'
    assert export['data'][2]['type'] == 'Funding'
    assert len(api.calls) == 8
    for i, (method, url, *_) in enumerate(api.calls):
        assert method == 'GET'
        assert '/api/v1/transaction-history?' in url
        hi = MS - max(i - 1, 0) * 86_400_000
        expected = {
            'startAt': [str(hi - 86_400_000 + 1)],
            'endAt': [str(hi)],
            'currency': ['USDT'],
            'forward': ['false'],
            'maxCount': ['50'],
        }
        if i == 1:
            expected['offset'] = ['77']
        assert api.params(i) == expected


@pytest.mark.parametrize(
    'second',
    [
        ledger(more=True),
        ledger(more='false'),
        ledger(BILL),
        ledger(BILL | {'offset': 88}),
        ledger(BILL | {'offset': False}),
        ledger(BILL | {'offset': 5, 'currency': 'XBT'}),
        ledger(BILL | {'offset': 5, 'time': MS + 1}),
        ledger(BILL | {'offset': 5, 'fee': None}),
        ledger(BILL | {'offset': 5, 'amount': 'NaN'}),
        TimeoutError(),
    ],
)
def test_ledger_partial(api: Wire, second: object) -> None:
    api.reply(ledger(BILL, more=True), second)
    assert run(BILLS + ' --export-dir .', '') == 1
    assert len(api.calls) == 2
    assert not list(Path.cwd().glob('vt-*.json'))


POSITIONS = f'--venue kucoin account get-position-history --symbol {SYM}'
CLOSED: dict[str, object] = {
    'symbol': SYM,
    'settleCurrency': 'USDT',
    'closeId': '150',
    'openTime': FIRST - 200,
    'closeTime': MS,
    'side': 'SHORT',
    'pnl': '8.8',
    'tradeFee': '0.012',
    'fundingFee': '-0.22',
    'positionSide': 'BOTH',
    'type': 'CLOSE_SHORT',
    'userId': 'private',
}


def test_closes(
    api: Wire, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(read, 'POSITION_PAGE', 2)
    api.reply(
        page(CLOSED, CLOSED | {'closeId': '151'}, totalNum=3, totalPage=2, pageSize=2),
        page(
            CLOSED | {'closeId': '149', 'closeTime': FIRST},
            currentPage=2,
            totalNum=3,
            totalPage=2,
            pageSize=2,
        ),
        page(CLOSED | {'closeId': '148', 'closeTime': FIRST - 1}, pageSize=2),
    )
    lo = FIRST - 100
    assert run(POSITIONS + f' --start-time {lo} --end-time {MS + 1} --export-dir .', '') == 0
    report = json.loads(capsys.readouterr().out)
    assert report['historyKind'] == 'position_history'
    assert report['windowField'] == 'closeTime'
    assert report['count'] == 4
    raw = Path(report['file']).read_text()
    assert 'userId' not in raw
    entries = json.loads(raw)['data']
    assert [item['closeId'] for item in entries] == ['150', '151', '149', '148']
    assert entries[0]['pnl'] == '8.8'
    assert entries[0]['tradeFee'] == '0.012'
    assert entries[0]['fundingFee'] == '-0.22'
    assert len(api.calls) == 3
    for i, (method, url, *_) in enumerate(api.calls):
        assert method == 'GET'
        assert '/api/v1/history-positions?' in url
        assert api.params(i) == {
            'from': [str(lo if i == 2 else FIRST)],
            'to': [str(FIRST - 1 if i == 2 else MS)],
            'symbol': [SYM],
            'limit': ['2'],
            'pageId': ['2' if i == 1 else '1'],
        }


@pytest.mark.parametrize(
    'bad',
    [
        {'symbol': 'ALTUSDTM'},
        {'settleCurrency': 'USDC'},
        {'closeId': ' '},
        {'closeTime': FIRST - 1},
        {'openTime': MS + 1},
        {'fundingFee': 'na'},
    ],
)
def test_invalid_closes(api: Wire, bad: dict[str, object]) -> None:
    api.reply(page(CLOSED | bad, pageSize=200))
    assert run(POSITIONS + ' --export-dir .', '') == 1
    assert not list(Path.cwd().glob('vt-*.json'))


def test_closes_retention_and_duplicates(api: Wire) -> None:
    with pytest.raises(SystemExit) as exc:
        run(POSITIONS + f' --start-time {MS - 100 * 86_400_000} --end-time {MS}', '')
    assert exc.value.code == 2
    assert not api.calls
    api.reply(page(CLOSED, CLOSED, pageSize=200))
    assert run(POSITIONS, '') == 1
    assert api.params(0)['limit'] == ['200']


def test_position_calendar_month(monkeypatch: pytest.MonkeyPatch, api: Wire) -> None:
    now = int(datetime(2024, 5, 31, tzinfo=UTC).timestamp()) * 1000 + 115
    earliest = int(datetime(2024, 2, 29, tzinfo=UTC).timestamp()) * 1000 + 115
    monkeypatch.setattr(read.time, 'time_ns', lambda: now * 1_000_000)
    with pytest.raises(SystemExit):
        run(POSITIONS + f' --start-time {earliest - 1} --end-time {earliest + 1000}', '')
    assert not api.calls
    api.reply(page(pageSize=200))
    assert run(POSITIONS + f' --start-time {earliest} --end-time {earliest + 1000}', '') == 0
    assert api.params(0)['from'] == [str(earliest)]


USDC = '--product usdc_perpetual --venue kucoin '


def test_usdc_contract_pages(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    sym = 'XBTUSDCM'
    identity = {'symbol': sym, 'settleCurrency': 'USDC'}
    api.reply(
        page(fill(7) | identity),
        page(CLOSED | identity, pageSize=read.POSITION_PAGE),
        ledger(BILL | {'currency': 'USDC', 'remark': sym}),
        *(ledger() for _ in range(6)),
    )
    for command in ('trade get-fill-history', 'account get-position-history', 'account get-bills'):
        assert run(USDC + command + ' --symbol ' + sym, '') == 0
        report = json.loads(capsys.readouterr().out)
        assert report['settle'] == 'USDC'
        assert report['quantityUnit'] == 'contract'
        assert report['count'] == 1
        if command.endswith('bills'):
            assert report['symbolCoverageVerified'] is False
            assert 'USDC' in report['warning']
            assert api.params()['currency'] == ['USDC']
        else:
            assert report['data'][0]['settleCurrency'] == 'USDC'
            assert api.params()['symbol'] == [sym]
        if command.endswith('fill-history'):
            assert report['data'][0]['feeCurrency'] == 'USDT'


def test_wrong_usdc_settlement(api: Wire) -> None:
    sym = 'XBTUSDCM'
    api.reply(
        page(fill(8) | {'symbol': sym, 'settleCurrency': 'USDT'}),
        page(CLOSED | {'symbol': sym}, pageSize=read.POSITION_PAGE),
        ledger(BILL | {'remark': sym}),
    )
    for command in ('trade get-fill-history', 'account get-position-history', 'account get-bills'):
        assert run(USDC + command + ' --symbol ' + sym + ' --export-dir .', '') == 1
    assert not list(Path('.').glob('vt-*.json'))


FINAL: dict[str, object] = {
    'size': 2,
    'dealSize': 1,
    'id': '1234',
    'symbol': SYM,
    'side': 'buy',
    'settleCurrency': 'USDT',
    'isActive': False,
    'status': 'done',
    'createdAt': MS - 10,
    'updatedAt': MS - 1,
    'stopTriggered': False,
    'remark': 'ignored',
}
TRIGGERED: dict[str, object] = FINAL | {
    'id': '2345',
    'stopTriggered': True,
    'stop': 'up',
    'stopPrice': '100',
    'stopPriceType': 'MP',
}


@pytest.mark.parametrize(
    ('product', 'symbol', 'settle'),
    [('usdt_perpetual', SYM, 'USDT'), ('usdc_perpetual', 'XBTUSDCM', 'USDC')],
)
@pytest.mark.parametrize('algo', [False, True])
def test_kucoin_order_history(
    api: Wire,
    product: str,
    symbol: str,
    settle: str,
    algo: bool,
    capsys: pytest.CaptureFixture[str],
) -> None:
    patch = {'symbol': symbol, 'settleCurrency': settle}
    api.reply(
        page(*(FINAL | patch | {'id': str(i)} for i in range(100, 150)), totalNum=51, totalPage=2),
        page(TRIGGERED | patch, currentPage=2, totalNum=51, totalPage=2),
    )
    cmd = 'get-algo-order-history' if algo else 'get-order-history'
    assert run(f'--venue kucoin --product {product} trade {cmd} --symbol {symbol}', '') == 0
    report = json.loads(capsys.readouterr().out)
    assert report['count'] == (1 if algo else 50)
    assert report['excluded'] == (50 if algo else 1)
    assert report['settle'] == settle
    assert report['quantityUnit'] == 'contract'
    assert report['data'][0]['algoId' if algo else 'ordId'] == ('2345' if algo else '100')
    assert 'ignored' not in str(report)
    assert api.params(1)['status'] == ['done']
    assert api.params(1)['currentPage'] == ['2']
    assert api.params(1)['symbol'] == [symbol]
    assert api.params(1)['endAt'] == [str(MS - 1)]


@pytest.mark.parametrize(
    'change',
    [
        {'isActive': True},
        {'settleCurrency': 'BTC'},
        {'status': 'open'},
        {'symbol': 'XBTUSDCM'},
        {'stopTriggered': True},
        {'createdAt': MS},
        {'stopPrice': '1'},
        {'dealSize': 3},
        {'stopTriggered': None},
    ],
)
def test_unexpected_completed_order(api: Wire, change: dict[str, object]) -> None:
    api.reply(page(FINAL | change))
    assert run(f'--venue kucoin trade get-order-history --symbol {SYM} --export-dir .', '') == 1
    assert not list(Path('.').glob('vt-*.json'))


@pytest.mark.parametrize(
    ('product', 'symbol'), [('coin_perpetual', 'XBTUSDM'), ('coin_futures', 'XBTMZ99')]
)
def test_xbt_archives(
    product: str, symbol: str, api: Wire, capsys: pytest.CaptureFixture[str]
) -> None:
    identity = {'symbol': symbol, 'settleCurrency': 'XBT'}
    api.reply(
        page(fill(10) | identity),
        page(CLOSED | identity, pageSize=read.POSITION_PAGE),
        page(FINAL | identity),
        page(TRIGGERED | identity),
        ledger(BILL | {'currency': 'XBT', 'remark': symbol}),
        *(ledger() for _ in range(6)),
    )
    for cmd in (
        'trade get-fill-history',
        'account get-position-history',
        'trade get-order-history',
        'trade get-algo-order-history',
        'account get-bills',
    ):
        assert run(f'--venue kucoin --product {product} {cmd} --symbol {symbol}', '') == 0
        result = json.loads(capsys.readouterr().out)
        assert result['count'] == 1
        assert result['settle'] == 'XBT'
        assert result['quantityUnit'] == 'contract'
    assert api.params()['currency'] == ['XBT']
    assert not api.queue


def test_wrong_delivery_series(api: Wire) -> None:
    api.reply(page(fill(1) | {'symbol': 'XBTMH99', 'settleCurrency': 'XBT'}))
    assert (
        run('--venue kucoin --product coin_futures trade get-fill-history --symbol XBTMZ99', '')
        == 1
    )
    assert len(api.calls) == 1
