"""Gate option bills have account scope even when a remark names a market."""

import asyncio
import json
import sys
from typing import TYPE_CHECKING

import pytest

from votli import create_exchange

from tests.fixtures import options as opt
from tests.helpers import run
from tests.rest_helpers import Wire


if TYPE_CHECKING:
    from pathlib import Path

    from votli.core.values import Row

CMD = opt.prefix('gate') + 'account get-bills'
FILTER = ' --from-ts 1777777777 --to-ts 1777777780 --bill-type fee'
ITEM = {
    'id': 1234567890123456789,
    'type': 'fee',
    'time': 1777777777.1234,
    'change': '-0.16',
    'balance': '7378.189',
    'text': opt.GA + ':25',
    'profile': 'unrelated',
}


@pytest.fixture
def api(monkeypatch: pytest.MonkeyPatch) -> Wire:
    wire = Wire(monkeypatch, 'gate', opt.HOSTS['gate'])
    wire.login()
    return wire


def test_option_account_book(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    api.reply([ITEM, ITEM | {'id': None, 'text': 'other'}])
    assert run(CMD + FILTER + ' --limit 2 --offset 5', '') == 0
    ((method, url, headers, body),) = api.calls
    assert method == 'GET'
    assert not body
    assert headers['SIGN']
    assert url.startswith('https://api.gateio.ws/api/v4/options/account_book?')
    assert api.params() == {
        'offset': ['5'],
        'limit': ['2'],
        'from': ['1777777777'],
        'to': ['1777777780'],
        'type': ['fee'],
    }
    output = capsys.readouterr().out
    assert 'unrelated' not in output
    result = json.loads(output)
    assert result['scope'] == 'option_account'
    assert not result['symbolCoverageVerified']
    assert 'instId' not in result
    assert 'quantityUnit' not in result
    assert result['offsetMayShift']
    assert result['possiblyTruncated']
    assert result['nextOffset'] == 7
    a, b = result['data']
    assert a['id'] == str(ITEM['id'])
    assert 'id' not in b
    assert a['time'] == '1777777777.1234'
    assert a['text'] == ITEM['text']
    assert 'text' not in b
    assert a['change'] == '-0.16'
    assert a['balance'] == '7378.189'
    assert a['currency'] == 'USDT'


def test_no_guessed_ids(api: Wire, capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    item = ITEM | {'id': None, 'type': 'point_fee'}
    api.reply([item, item, ITEM | {'type': 'new_type'}])
    assert run(CMD + f' --export-dir {tmp_path}', '') == 0
    assert 'type' not in api.params()
    report = json.loads(capsys.readouterr().out)
    assert report['count'] == 3
    assert 'data' not in report
    rows = json.loads(next(tmp_path.glob('vt-*.json')).read_text())['data']
    assert rows[0] == rows[1]
    assert rows[0]['currency'] == 'POINT'
    assert rows[2]['currency'] is None


def test_native_binding(api: Wire, monkeypatch: pytest.MonkeyPatch) -> None:
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        monkeypatch.setattr(stream, 'isatty', lambda: True)
    api.reply([])

    async def check() -> None:
        async with create_exchange('gate', product='option') as client:
            report = await client.account.get_bills(offset=1, bill_type='set')
            assert report.final['possiblyTruncated']
            assert report.final['action'] == 'get_bills'
            assert report.final['product'] == 'option'

    asyncio.run(check())
    assert api.params() == {'offset': ['1'], 'type': ['set'], 'limit': ['100']}


@pytest.mark.parametrize(
    'change',
    [
        {'currency': 'BTC'},
        {'id': True},
        {'change': 'NaN'},
        {'type': 'dnw'},
        {'time': 1777777776},
        {'time': 1777777782},
        {'balance': None},
        {'time': 1777777777000},
    ],
)
def test_bad_bill(api: Wire, change: Row) -> None:
    api.reply([ITEM | change])
    assert run(CMD + FILTER, '') == 1


@pytest.mark.parametrize(
    'cmd',
    [
        CMD + ' --offset -1',
        CMD + ' --from-ts 20 --to-ts 10',
        CMD + ' --bill-type unknown',
        opt.prefix('okx') + 'account get-bills',
        opt.prefix('bybit') + 'account get-bills',
        opt.prefix('binance') + 'account get-bills',
    ],
)
def test_scope(api: Wire, cmd: str) -> None:
    with pytest.raises(SystemExit) as exc:
        run(cmd, '')
    assert exc.value.code == 2
    assert not api.calls


def test_signed_read_without_terminal(api: Wire, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys.stdin, 'isatty', lambda: False)
    api.reply([ITEM])
    assert run(CMD, '') == 0
    assert len(api.calls) == 1
    assert api.calls[0][2]['SIGN']
