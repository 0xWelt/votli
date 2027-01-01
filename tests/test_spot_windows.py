"""Spot archives pass one frozen, half-open interval through native time parameters."""

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from votli.products.spot import records

from tests.fixtures import htx, kucoin
from tests.fixtures import spot as fx
from tests.helpers import run
from tests.rest_helpers import Wire


NOW = 1_800_000_000_123
START = NOW - 2 * records.DAY
END = START + 8765
HOSTS = fx.ORIGINS | {'mexc': 'api.mexc.com', 'htx': 'api.huobi.pro', 'kucoin': 'api.kucoin.com'}
CASES = {
    'okx': (fx.okx(), 'begin', 'end'),
    'binance': ([], 'startTime', 'endTime'),
    'mexc': ([], 'startTime', 'endTime'),
    'bybit': (
        fx.bybit({'category': 'spot', 'list': [], 'nextPageCursor': ''}),
        'startTime',
        'endTime',
    ),
    'bitget': (fx.bitget([]), 'startTime', 'endTime'),
    'kucoin': (kucoin.good({'items': []}), 'startAt', 'endAt'),
    'gate': ([], 'from', 'to'),
    'htx': (htx.ok([]), 'start-time', 'end-time'),
}


@pytest.fixture(autouse=True)
def freeze(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(records, 'time', SimpleNamespace(time_ns=lambda: NOW * 1_000_000))


@pytest.mark.parametrize('kind', ['order', 'fill'])
@pytest.mark.parametrize('venue', CASES)
def test_archive_dates(
    venue: str, kind: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    api = Wire(monkeypatch, venue, HOSTS[venue])
    api.login()
    page, lower, upper = CASES[venue]
    if venue == 'htx' and kind == 'order':
        api.reply(htx.ok([htx.ACCOUNT]))
    api.reply(page)
    symbol = 'BTC-USDT' if venue == 'kucoin' else fx.SYMBOLS.get(venue, 'BTCUSDT')
    cmd = fx.prefix(venue) + f'trade get-{kind}-history --symbol {symbol}'
    assert run(cmd + f' --start-time {START} --end-time {END} --export-dir .', '') == 0
    receipt = json.loads(capsys.readouterr().out)
    result = json.loads(Path(receipt['file']).read_text())
    assert (result['startMs'], result['endMs']) == (START, END)
    assert result['data'] == []
    lo, hi = (START // 1000, (END + 999) // 1000) if venue == 'gate' else (START, END - 1)
    assert api.params()[lower] == [str(lo)]
    assert api.params()[upper] == [str(hi)]
    assert not api.queue


@pytest.mark.parametrize(
    'args',
    [
        f'--start-time {START}',
        f'--end-time {END}',
        f'--start-time {START} --end-time {START}',
        f'--start-time {START} --end-time {NOW + 1}',
        f'--start-time {START // 1000} --end-time {END // 1000}',
        f'--start-time {NOW - 8 * records.DAY} --end-time {END}',
        f'--start-time {NOW - 9 * records.DAY} --end-time {NOW}',
    ],
)
def test_impossible_order_window(args: str, monkeypatch: pytest.MonkeyPatch) -> None:
    api = Wire(monkeypatch, 'okx', HOSTS['okx'])
    with pytest.raises(SystemExit) as err:
        run(fx.prefix('okx') + 'trade get-order-history --symbol BTC-USDT ' + args, '')
    assert err.value.code == 2
    assert not api.calls
