"""Native spot ledger fixtures with signed, asset-scoped changes. No credentials or network."""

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
START = END - 7 * 86_400_000


@pytest.fixture(autouse=True)
def freeze(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(records, 'time', SimpleNamespace(time_ns=lambda: END * 1_000_000))
    monkeypatch.setattr(records, 'sleep', AsyncMock())


def private(monkeypatch: pytest.MonkeyPatch, venue: str) -> Wire:
    api = Wire(monkeypatch, venue, fx.ORIGINS[venue])
    api.login()
    return api


def command(venue: str) -> str:
    return fx.prefix(venue) + 'account get-bills --asset usdt'


def ok_bill(i: int) -> Row:
    return {
        'ccy': 'USDT',
        'instType': 'SPOT',
        'instId': 'BTC-USDT',
        'billId': str(i),
        'ts': str(START + i),
        'balChg': '-0.0123',
        'type': '2',
        'fee': '-0.0001',
        'uid': 'sensitive',
    }


def test_okx_daily_changes(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    api = private(monkeypatch, 'okx')
    api.reply(fx.okx(*(ok_bill(i) for i in range(101, 1, -1))), fx.okx(ok_bill(1)))
    assert run(command('okx') + ' --export-dir .', '') == 0
    info = json.loads(capsys.readouterr().out)
    assert 'data' not in info
    path = Path(info['file'])
    assert path.stat().st_mode & 0o777 == 0o600
    result = json.loads(path.read_text())
    assert result['kind'] == 'bills'
    assert 'instId' not in result
    assert result['count'] == 101
    assert result['asset'] == 'USDT'
    assert result['symbolCoverageVerified'] is False
    assert result['data'][0]['balChg'] == '-0.0123'
    assert result['data'][0]['fee'] == '-0.0001'
    assert 'sensitive' not in str(result)
    assert api.params(1)['after'] == ['2']
    assert api.params(1)['ccy'] == ['USDT']
    assert api.params(0)['instType'] == ['SPOT']
    assert urlsplit(api.calls[0][1]).path == '/api/v5/account/bills'


BY: Row = {
    'currency': 'USDT',
    'category': 'spot',
    'transactionTime': str(START),
    'change': '+3.02',
    'fee': '-1',
    'type': 'TRADE',
    'id': 'A123',
    'user': 'sensitive',
}


def by_page(*items: Row, cursor: str = '') -> Row:
    return fx.bybit({'list': list(items), 'nextPageCursor': cursor})


def test_bybit_signed_changes(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    api = private(monkeypatch, 'bybit')
    api.reply(by_page(BY, cursor='v%3A1'), by_page(BY | {'id': 'B'}))
    assert run(command('bybit'), '') == 0
    report = json.loads(capsys.readouterr().out)
    assert report['count'] == 2
    assert 'sensitive' not in str(report)
    assert report['data'][0]['change'] == '+3.02'
    assert report['data'][0]['billId'] == 'A123'
    assert report['data'][0]['fee'] == '-1'
    assert api.params()['cursor'] == ['v:1']
    assert api.params()['currency'] == ['USDT']
    assert api.params()['category'] == ['spot']
    assert api.params()['accountType'] == ['UNIFIED']


def bit_bill(i: int) -> Row:
    return {
        'coin': 'USDT',
        'cTime': str(START + i),
        'billId': str(i),
        'businessType': 'BUY',
        'size': '1',
        'fees': '0.002',
        'comment': 'sensitive',
    }


def test_bitget_cursor(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    api = private(monkeypatch, 'bitget')
    api.reply(
        fx.bitget([bit_bill(i) for i in range(2, 502)]),
        fx.bitget([bit_bill(1) | {'cTime': str(START)}]),
    )
    assert run(command('bitget'), '') == 0
    result = json.loads(capsys.readouterr().out)
    assert result['count'] == 501
    assert result['data'][0]['fees'] == '0.002'
    assert 'sensitive' not in str(result)
    assert api.params()['coin'] == ['USDT']
    assert api.params()['idLessThan'] == ['2']
    assert api.params()['startTime'] == [str(START - 1)]


GATE = {
    'currency': 'USDT',
    'time': END - 1,
    'type': 'trade',
    'code': 'deal',
    'id': '77',
    'balance': '1',
    'change': '-1',
    'text': 'sensitive',
}


def test_gate_python(monkeypatch: pytest.MonkeyPatch) -> None:
    api = private(monkeypatch, 'gate')
    api.reply([GATE, GATE | {'time': END, 'id': '99'}])
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        monkeypatch.setattr(stream, 'isatty', lambda: True)

    async def check() -> None:
        async with create_exchange('gate', product='spot') as ex:
            result = await ex.account.get_bills(asset='USDT')
            assert result.final['count'] == 1
            assert result.final['scope'] == 'spot/account_book'
            assert 'sensitive' not in str(result.final)

    asyncio.run(check())
    assert api.params()['from'] == [str(START // 1000)]


@pytest.mark.parametrize(
    ('venue', 'page'),
    [
        ('okx', fx.okx(ok_bill(1) | {'instType': 'MARGIN'})),
        ('okx', fx.okx(ok_bill(1) | {'ccy': 'BTC'})),
        ('okx', fx.okx(ok_bill(1), ok_bill(1))),
        ('bybit', by_page(BY | {'change': 'NaN'})),
        ('bybit', by_page(BY | {'category': 'linear'})),
        ('bybit', by_page(BY | {'transactionTime': END})),
        ('bybit', by_page(cursor='again')),
        ('bitget', fx.bitget([bit_bill(1) | {'coin': 'BTC'}])),
        ('bitget', fx.bitget([bit_bill(1) | {'size': '--1'}])),
        ('gate', [GATE, GATE]),
        ('gate', [GATE | {'id': None}]),
    ],
)
def test_bad_page(monkeypatch: pytest.MonkeyPatch, venue: str, page: object) -> None:
    api = private(monkeypatch, venue)
    api.reply(page, page)
    assert run(command(venue) + ' --export-dir .', '') == 1
    assert not list(Path().glob('*.json'))


def test_ledger_scope(monkeypatch: pytest.MonkeyPatch) -> None:
    api = Wire(monkeypatch, 'binance', 'api.binance.com')
    assert run(command('binance'), '') == 3
    for args in ('', ' --symbol BTC-USDT', ' --asset BTC/USDT'):
        with pytest.raises(SystemExit):
            run(fx.prefix('okx') + 'account get-bills' + args, '')
    assert not api.calls


def ku_entry(n: int) -> Row:
    return {
        'currency': 'USDT',
        'accountType': 'TRADE_HF',
        'direction': 'out',
        'id': str(n),
        'createdAt': str(START + n),
        'bizType': 'TRADE_EXCHANGE',
        'amount': '1.5',
        'fee': '0.01',
        'context': 'sensitive',
    }


def test_kucoin_ledger(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    api = Wire(monkeypatch, 'kucoin', 'api.kucoin.com')
    api.login()
    api.reply(ku.good([ku_entry(i) for i in range(101, 1, -1)]), ku.good([ku_entry(1)]))
    assert run(command('kucoin'), '') == 0
    result = json.loads(capsys.readouterr().out)
    assert result['count'] == 101
    assert result['scope'] == 'TRADE_HF'
    assert result['data'][0]['direction'] == 'out'
    assert result['data'][0]['amount'] == '1.5'
    assert 'sensitive' not in str(result)
    assert api.params(1)['lastId'] == ['2']
    assert api.params(1)['currency'] == ['USDT']
    assert urlsplit(api.calls[1][1]).path == '/api/v1/hf/accounts/ledgers'


HTX = {
    'account-id': 404,
    'currency': 'usdt',
    'transact-time': START,
    'transact-type': 'transact-fee',
    'record-id': 4321,
    'transact-amt': '-0.00000011',
    'user-id': 'sensitive',
}


def test_htx_hourly(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    api = Wire(monkeypatch, 'htx', 'api.huobi.pro')
    api.login()
    api.reply(
        ht.ok([ht.ACCOUNT]),
        ht.ok([HTX]) | {'next-id': 4322},
        ht.ok([HTX | {'record-id': 4322}]),
        *[ht.ok([]) for _ in range(166)],
        ht.ok([HTX | {'record-id': 9999, 'transact-time': END - 1}]),
    )
    assert run(command('htx'), '') == 0
    result = json.loads(capsys.readouterr().out)
    assert result['count'] == 3
    assert result['asset'] == 'USDT'
    assert result['data'][0]['billId'] == '9999'
    assert result['data'][0]['transact-amt'] == '-0.00000011'
    assert 'sensitive' not in str(result)
    assert 'account-id' not in str(result)
    assert len(api.calls) == 170
    assert api.params(1)['start-time'] == [str(START)]
    assert api.params(2)['start-time'] == [str(START)]
    assert api.params(2)['from-id'] == ['4322']
    assert api.params(3)['start-time'] == [str(START + 3_600_000)]
    assert 'from-id' not in api.params(3)
    assert api.params()['end-time'] == [str(END - 1)]
    assert api.params()['currency'] == ['usdt']
    assert api.params()['account-id'] == ['404']
    assert urlsplit(api.calls[1][1]).path == '/v1/account/history'


@pytest.mark.parametrize(
    'update',
    [
        {'account-id': 405},
        {'transact-time': START + 3_600_000},
        {'record-id': None},
        {'currency': 'btc'},
        {},
    ],
)
def test_htx_incomplete(monkeypatch: pytest.MonkeyPatch, update: Row) -> None:
    api = Wire(monkeypatch, 'htx', 'api.huobi.pro')
    api.login()
    api.reply(
        ht.ok([ht.ACCOUNT]),
        ht.ok([HTX | update]) | {'next-id': 4322},
        ht.ok([]) | {'next-id': 4322},
    )
    assert run(command('htx') + ' --export-dir .', '') == 1
    assert not list(Path().glob('*.json'))


@pytest.mark.parametrize(
    'update', [{'direction': 'bad'}, {'accountType': 'MARGIN'}, {'id': 'abc'}, {'currency': 'btc'}]
)
def test_ku_wrong_ledger(monkeypatch: pytest.MonkeyPatch, update: Row) -> None:
    api = Wire(monkeypatch, 'kucoin', 'api.kucoin.com')
    api.login()
    api.reply(ku.good([ku_entry(1) | update]))
    assert run(command('kucoin') + ' --export-dir .', '') == 1
    assert not list(Path().glob('*.json'))
