"""Verify native HTX query bounds and identities on synthetic V5 pages."""

import asyncio
import json
import sys
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from votli import HTX
from votli.cex.htx import history

from tests.helpers import run
from tests.rest_helpers import Wire
from tests.test_htx import MS, SYM, v5


COMMAND = '--venue htx trade get-fill-history --symbol BTC-USDT'
START = MS - 48 * 3_600_000 + 1
MID = (START + MS) // 2


def fill(i: int, stamp: int) -> dict[str, object]:
    return {
        'id': str(i),
        'trade_id': str(i + 20),
        'order_id': '33',
        'created_time': stamp,
        'contract_type': 'swap',
        'contract_code': SYM,
        'side': 'sell',
        'trade_price': '122.12',
        'trade_volume': '2',
        'trade_fee': '-0.11',
        'fee_currency': 'USDT',
    }


@pytest.fixture
def api(monkeypatch: pytest.MonkeyPatch) -> Wire:
    api = Wire(monkeypatch, 'htx', 'api.hbdm.com')
    api.login()
    monkeypatch.setattr(history.time, 'time_ns', lambda: MS * 1_000_000)
    monkeypatch.setattr(history, 'sleep', AsyncMock())
    monkeypatch.setattr(history, 'LIMIT', 3)
    return api


def test_split_and_export(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    left = [fill(1, START), fill(2, MID)]
    right = [fill(3, MID + 1), fill(4, MS)]
    api.reply(v5([*right, left[1]]), v5(left), v5([right[0] | {'private': 'omit'}, right[1]]))
    assert run(COMMAND + ' --export-dir .', '') == 0
    report = json.loads(capsys.readouterr().out)
    assert 'data' not in report
    assert report['source'] == '/v5/trade/order/details'
    assert report['startMs'] == START
    assert report['endMs'] == MS + 1
    assert report['instId'] == SYM
    assert report['quantityUnit'] == 'contract'
    assert report['count'] == 4
    assert json.loads(Path(report['file']).read_text())['data'] == list(reversed(left + right))
    assert len(api.calls) == 3
    for i, (lo, hi) in enumerate([(START, MS), (START, MID), (MID + 1, MS)]):
        assert api.calls[i][0] == 'GET'
        assert api.calls[i][1].split('?')[0] == 'https://api.hbdm.com/v5/trade/order/details'
        assert api.params(i)['contract_code'] == [SYM]
        assert api.params(i)['start_time'] == [str(lo)]
        assert api.params(i)['end_time'] == [str(hi)]
        assert api.params(i)['limit'] == ['3']


@pytest.mark.parametrize(
    'bad',
    [
        [fill(1, MS + 1)],
        [fill(1, START - 1)],
        [fill(1, MS) | {'contract_type': 'quarter'}],
        [fill(1, MS) | {'contract_code': 'ETH-USDT'}],
        [fill(1, MS) | {'trade_fee': None}],
        [fill(1, MS) | {'trade_id': ''}],
        [fill(1, MS), fill(1, MS)],
        [fill(1, MS), fill(2, MS) | {'trade_id': '21'}],
        [fill(i, MS) for i in range(1, 5)],
    ],
)
def test_malformed(api: Wire, bad: object) -> None:
    api.reply(v5(bad))
    assert run(COMMAND + ' --export-dir .', '') == 1
    assert not list(Path.cwd().glob('vt-*.json'))


@pytest.mark.parametrize(
    'last', [v5([]), v5([fill(3, MS) | {'trade_price': '42'}]), TimeoutError()]
)
def test_changed_page(api: Wire, last: object) -> None:
    a = [fill(1, START), fill(2, MID)]
    api.reply(v5([*a, fill(3, MS)]), v5(a), last)
    assert run(COMMAND + ' --export-dir .', '') == 1
    assert not list(Path.cwd().glob('vt-*.json'))


def test_empty_and_restricted(api: Wire, monkeypatch: pytest.MonkeyPatch) -> None:
    async def check() -> None:
        async with HTX() as venue:
            result = await venue.trade.get_fill_history(symbol=SYM)
        assert result.code == 0
        assert result.final['count'] == 0
        assert result.final['data'] == []

    for stream in (sys.stdout, sys.stderr):
        monkeypatch.setattr(stream, 'isatty', lambda: True)
    api.reply(v5([]))
    asyncio.run(check())
    assert (
        run(
            '--venue htx --product usdt_futures trade get-fill-history --symbol BTC-USDT-991225', ''
        )
        == 3
    )
    assert len(api.calls) == 1
