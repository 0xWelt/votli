"""One disposable signer and exactly one intercepted V3 request per bill page."""

import asyncio
import json
import sys
from typing import TYPE_CHECKING

import pytest

from votli import create_exchange

from tests.fixtures.aster import CASH, PERP, SYMBOL, TIME, USER, connect, endpoint, prefix, sign
from tests.helpers import run


if TYPE_CHECKING:
    from pathlib import Path
    from unittest.mock import Mock

    from votli.core.values import Row

CMD = 'account get-bills'
WINDOW = f' --start-time {TIME} --end-time {TIME + 30}'
SPOT: Row = {
    'type': 'TRADE_SOURCE',
    'balanceDelta': '-500.00000000',
    'asset': 'ASTER',
    'tranId': 1759115482304540227,
    'time': TIME,
    'symbol': '',
    'tradeId': None,
    'balanceInfo': 'secret-note',
}
INCOME: Row = {
    'incomeType': 'FUNDING_FEE',
    'income': '-0.01230000',
    'asset': 'USDT',
    'tranId': '9689322392',
    'time': TIME + 1,
    'symbol': SYMBOL,
    'tradeId': '',
    'info': 'secret-note',
}


def page(*entries: Row) -> Row:
    return {'rows': entries, 'total': len(entries), 'page': 1, 'limit': 2, 'hasMore': False}


def test_cash_transaction(
    wire: Mock, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    api = connect(monkeypatch, cash=True)
    api.reply([SPOT])
    args = ' --asset ASTER --bill-type TRADE_SOURCE --limit 1'
    assert run(CASH + CMD + WINDOW + args + sign(wire), '') == 0
    raw = capsys.readouterr().out
    item = json.loads(raw)
    assert item['possiblyTruncated']
    assert item['scope'] == 'asset'
    assert item['data'] == [
        {
            'asset': 'ASTER',
            'symbol': None,
            'tradeId': None,
            'type': 'TRADE_SOURCE',
            'amount': '-500.00000000',
            'time': TIME,
            'tranId': str(SPOT['tranId']),
        }
    ]
    assert item['nativeFilters'] == {
        'type': 'TRADE_SOURCE',
        'asset': 'ASTER',
        'limit': 1,
        'startTime': TIME,
        'endTime': TIME + 29,
    }
    assert api.calls[0][1].startswith(endpoint(True) + 'transactionHistory?')
    assert api.params()['type'] == ['TRADE_SOURCE']
    assert 'page' not in api.params()
    assert not any(s in raw for s in (USER, 'secret-note', api.params()['signature'][0]))
    wire.credentials.assert_called_once()


def test_income_id_scope(
    wire: Mock, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    api = connect(monkeypatch, cash=False)
    api.reply(
        page(INCOME, INCOME | {'incomeType': 'COMMISSION', 'tradeId': '45'})
        | {'total': 5, 'page': 2, 'hasMore': True}
    )
    args = f' --limit 2 --page 2 --symbol {SYMBOL} --export-dir {tmp_path}'
    assert run(PERP + CMD + WINDOW + args + sign(wire), '') == 0
    item = json.loads(capsys.readouterr().out)
    assert 'data' not in item
    report = (tmp_path / item['file']).read_text()
    assert 'secret-note' not in report
    assert USER not in report
    output = json.loads(report)
    assert output['identityFields'] == ['type', 'tranId']
    assert [i['type'] for i in output['data']] == ['FUNDING_FEE', 'COMMISSION']
    assert [i['tradeId'] for i in output['data']] == [None, '45']
    assert output['nextPage'] == 3
    assert output['possiblyTruncated']
    assert api.calls[0][1].startswith(endpoint(False) + 'incomePage?')
    assert api.params()['symbol'] == [SYMBOL]
    assert api.params()['page'] == ['2']
    assert api.params()['endTime'] == [str(TIME + 29)]
    wire.credentials.assert_called_once()


def test_last_offset(
    wire: Mock, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    api = connect(monkeypatch, cash=False)
    api.reply(page(INCOME) | {'limit': 1, 'total': 100001, 'page': 100000, 'hasMore': True})
    cmd = PERP + CMD + ' --page 100000 --limit 1 --bill-type FUNDING_FEE'
    assert run(cmd + sign(wire), '') == 0
    out = json.loads(capsys.readouterr().out)
    assert out['narrowWindow']
    assert out['nextPage'] is None
    assert api.params()['incomeType'] == ['FUNDING_FEE']


@pytest.mark.parametrize(
    ('cash', 'args'),
    [
        (True, ' --symbol BTCUSDT'),
        (True, ' --page 1'),
        (False, ' --asset USDT'),
        (False, ' --symbol BTCUSDT --bill-type TRANSFER'),
        (False, ' --page 101 --limit 1000'),
        (True, f' --start-time {TIME}'),
        (False, ' --limit 1001'),
    ],
)
def test_invalid_filters(
    wire: Mock, monkeypatch: pytest.MonkeyPatch, args: str, *, cash: bool
) -> None:
    api = connect(monkeypatch, cash=cash)
    with pytest.raises(SystemExit) as exc:
        run(prefix(cash) + CMD + args + sign(wire), '')
    assert exc.value.code == 2
    assert not api.calls
    wire.credentials.assert_not_called()


@pytest.mark.parametrize(
    'bad',
    [
        page(INCOME, INCOME),
        page(INCOME) | {'hasMore': 1},
        page(INCOME) | {'total': 2},
        page(INCOME) | {'page': True},
        page(INCOME) | {'limit': 3},
        page(INCOME | {'user': 'wrong'}),
        page(INCOME | {'symbol': 'OTHER'}),
        page(INCOME | {'tranId': True}),
        page(INCOME | {'time': TIME + 30}),
        page(INCOME | {'income': '--1'}),
        page(INCOME, INCOME | {'tranId': 3, 'time': TIME}),
    ],
)
def test_no_unverified_export(
    wire: Mock, monkeypatch: pytest.MonkeyPatch, bad: Row, tmp_path: Path
) -> None:
    api = connect(monkeypatch, cash=False)
    api.reply(bad)
    initial = set(tmp_path.iterdir())
    cmd = PERP + CMD + f' --limit 2 --symbol {SYMBOL} --export-dir {tmp_path}'
    assert run(cmd + WINDOW + sign(wire), '') == 1
    assert set(tmp_path.iterdir()) == initial
    assert len(api.calls) == 1


def test_cash_types_share_id(wire: Mock, monkeypatch: pytest.MonkeyPatch) -> None:
    api = connect(monkeypatch, cash=True)
    api.reply([SPOT, SPOT | {'type': 'TRADE_TARGET', 'asset': 'BTC', 'balanceDelta': '0.002'}])
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        monkeypatch.setattr(stream, 'isatty', lambda: True)
    auth = sign(wire).split()

    async def read() -> None:
        async with create_exchange('aster', product='spot') as ex:
            result = await ex.account.get_bills(address=USER, signer=auth[3], nonce=int(auth[5]))
            assert result.final['count'] == 2

    asyncio.run(read())


@pytest.mark.parametrize(
    'bad',
    [
        [SPOT, SPOT],
        [SPOT | {'asset': 'USDT'}],
        [SPOT | {'type': 'TRANSFER'}],
        [SPOT | {'tradeId': False}],
        [SPOT | {'balanceDelta': 'nan'}],
    ],
)
def test_wrong_cash_entry(wire: Mock, monkeypatch: pytest.MonkeyPatch, bad: list[Row]) -> None:
    api = connect(monkeypatch, cash=True)
    api.reply(bad)
    assert run(CASH + CMD + ' --asset ASTER --bill-type TRADE_SOURCE' + sign(wire), '') == 1


def test_empty_page_after_end(
    wire: Mock, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    api = connect(monkeypatch, cash=False)
    api.reply(page() | {'total': 2, 'page': 3})
    assert run(PERP + CMD + ' --limit 2 --page 3' + WINDOW + sign(wire), '') == 0
    result = json.loads(capsys.readouterr().out)
    assert not result['data']
    assert result['total'] == 2
    assert not result['hasMore']
    assert result['possiblyTruncated']
