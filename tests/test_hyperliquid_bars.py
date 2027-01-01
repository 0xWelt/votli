"""Recorded shapes with synthetic data only, including partial terminal intervals."""

import asyncio
import json
from typing import TYPE_CHECKING

import pytest

from votli import create_exchange
from votli.exchanges.hyperliquid import bars

from tests.fixtures.hyperliquid import CASH, META, PERP, SPOT
from tests.helpers import run
from tests.rest_helpers import Wire


if TYPE_CHECKING:
    from votli.core.values import Row


NOW = 1_799_998_876_543
HOUR = bars.HOUR
OPEN = NOW // HOUR * HOUR
CMD = 'market get-candles --symbol '


@pytest.fixture
def api(monkeypatch: pytest.MonkeyPatch) -> Wire:
    monkeypatch.setattr(bars.time, 'time_ns', lambda: NOW * 1_000_000)
    return Wire(monkeypatch, 'hyperliquid', 'api.hyperliquid.xyz')


def bar(start: int = OPEN) -> Row:
    return {
        't': start,
        'T': start + HOUR - 1,
        'o': '0.1230',
        'h': '1',
        'l': '0.10',
        'c': '0.2000',
        'n': 8,
        'v': '12.1234567891234567890',
        'i': '1h',
        's': 'BTC',
    }


@pytest.mark.parametrize(('code', 'base'), [('@107', 'HYPE'), ('PURR/USDC', 'PURR')])
def test_spot_native_snapshot(
    api: Wire, code: str, base: str, capsys: pytest.CaptureFixture[str]
) -> None:
    old = OPEN - 2 * HOUR
    api.reply(SPOT, [bar() | {'s': code}, bar(old) | {'s': code}])
    assert run(CASH + CMD + code + ' --limit 3', '') == 0
    result = json.loads(capsys.readouterr().out)
    assert result['includesOpenCandle'] is True
    assert result['missingIntervals'] == 1
    assert result['retentionLimit'] == 5000
    assert (result['baseUnit'], result['quoteUnit']) == (base, 'USDC')
    first, last = result['data']
    assert first['intervalElapsed'] is True
    assert first['openTime'] == old
    assert last['closed'] is None
    assert last['intervalElapsed'] is False
    assert last['closeTime'] == OPEN + HOUR - 1
    assert (last['volume'], last['open']) == (bar()['v'], '0.1230')
    assert api.body(0) == {'type': 'spotMeta'}
    assert api.body() == {
        'type': 'candleSnapshot',
        'req': {'coin': code, 'interval': '1h', 'startTime': old, 'endTime': NOW},
    }


@pytest.mark.parametrize(('interval', 'width'), bars.INTERVALS.items())
def test_native_intervals(api: Wire, interval: str, width: int) -> None:
    start = NOW // width * width
    api.reply(META, [bar(start) | {'T': start + width - 1, 'i': interval}])
    assert run(PERP + CMD + f'BTC --limit 1 --interval {interval}', '') == 0
    assert api.body(0) == {'type': 'meta'}
    assert api.body()['req'] == {
        'coin': 'BTC',
        'interval': interval,
        'startTime': start,
        'endTime': NOW,
    }


def test_python_limit(api: Wire) -> None:
    async def read() -> None:
        async with create_exchange('hyperliquid', product='usdc_perpetual') as client:
            result = await client.market.get_candles(symbol='BTC', limit=5000)
            assert result.final['data'] == []
            assert result.final['includesOpenCandle'] is False

    api.reply(META, [])
    asyncio.run(read())
    assert api.body()['req'] == {
        'coin': 'BTC',
        'interval': '1h',
        'startTime': OPEN - 4999 * HOUR,
        'endTime': NOW,
    }


@pytest.mark.parametrize('args', ['--interval 9m', '--limit 5001'])
def test_unsupported(api: Wire, args: str) -> None:
    assert run(PERP + CMD + 'BTC ' + args, '') == 3
    assert not api.calls


@pytest.mark.parametrize('coin', ['@107', 'OLD'])
def test_no_cross_product_guess(api: Wire, coin: str) -> None:
    api.reply(META)
    assert run(PERP + CMD + coin, '') == 1
    assert len(api.calls) == 1


@pytest.mark.parametrize(
    'data',
    [
        [bar(), bar()],
        [bar(OPEN - HOUR * 100)],
        [bar(OPEN + HOUR)],
        [bar(OPEN + 1)],
        *[
            [bar() | patch]
            for patch in (
                {'s': '@107'},
                {'i': '4h'},
                {'T': OPEN},
                {'l': '0.5'},
                {'n': True},
                {'v': -1},
                {'c': 1.0},
            )
        ],
    ],
)
def test_malformed(api: Wire, data: object) -> None:
    api.reply(META, data)
    assert run(PERP + CMD + 'BTC', '') == 1


RATES = 'market get-funding-rate-history --symbol BTC'
RATE = {'coin': 'BTC', 'fundingRate': '-0.000000010', 'premium': '0.00004000', 'time': OPEN + 45}


def test_hourly_rate_paging(
    api: Wire, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(bars, 'FUNDING_PAGE', 2)
    early = OPEN - 2 * HOUR
    api.reply(META, [RATE | {'time': early + 38}, RATE | {'time': OPEN - HOUR + 63}], [RATE])
    assert run(PERP + RATES + ' --limit 2', '') == 0
    report = json.loads(capsys.readouterr().out)
    assert report['count'] == 2
    assert report['missingIntervals'] == 0
    first, last = report['data']
    assert first['fundingTime'] == OPEN - HOUR + 63
    assert last == {
        'fundingTime': OPEN + 45,
        'kind': 'settled',
        'sourceField': 'fundingRate',
        'rate': RATE['fundingRate'],
        'premium': RATE['premium'],
    }
    query = {'type': 'fundingHistory', 'coin': 'BTC', 'startTime': early, 'endTime': NOW}
    assert api.body(1) == query
    assert api.body(2) == query | {'startTime': OPEN - HOUR + 64}


@pytest.mark.parametrize('entries', [[], [RATE | {'time': OPEN - HOUR + 3}]])
def test_missing_rate(
    api: Wire, entries: list[dict[str, object]], capsys: pytest.CaptureFixture[str]
) -> None:
    api.reply(META, entries)
    assert run(PERP + RATES + ' --limit 2', '') == 0
    result = json.loads(capsys.readouterr().out)
    assert result['missingIntervals'] == 2 - len(entries)
    assert len(result['data']) == len(entries)


def test_rate_preflight(api: Wire) -> None:
    assert run(PERP + RATES + ' --limit 501', '') == 3
    assert run(CASH + RATES, '') == 3
    assert not api.calls


@pytest.mark.parametrize(
    'bad',
    [
        [RATE, RATE],
        [RATE, RATE | {'time': OPEN + 53}],
        *[
            [RATE | patch]
            for patch in (
                {'coin': 'ETH'},
                {'premium': None},
                {'fundingRate': 'NaN'},
                {'time': NOW + 1},
                {'time': OPEN - 2 * HOUR - 1},
            )
        ],
    ],
)
def test_unverified_rate(api: Wire, bad: object) -> None:
    api.reply(META, bad)
    assert run(PERP + RATES + ' --limit 2', '') == 1


def test_missing_intermediate_rate(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    api.reply(META, [RATE | {'time': OPEN - 2 * HOUR}, RATE])
    assert run(PERP + RATES + ' --limit 2', '') == 0
    report = json.loads(capsys.readouterr().out)
    assert report['count'] == 2
    assert report['missingIntervals'] == 1


def test_incomplete_window(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    start = OPEN - 3 * HOUR + 1
    api.reply(META, [bar(OPEN - 2 * HOUR)])
    cmd = PERP + CMD + f'BTC --start-time {start} --end-time {NOW} --limit 2'
    assert run(cmd, '') == 0
    assert api.body()['req'] == {
        'coin': 'BTC',
        'interval': '1h',
        'startTime': OPEN - 2 * HOUR,
        'endTime': OPEN - 1,
    }
    result = json.loads(capsys.readouterr().out)
    assert result['missingIntervals'] == 1
    assert result['remainingWindows'] == [{'startMs': OPEN, 'endMs': NOW}]
    assert result['possiblyTruncated']
    api.reply(META, [bar(OPEN)])
    assert run(cmd, '') == 1


def test_no_openings(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    api.reply(META)
    cmd = PERP + CMD + f'BTC --start-time {OPEN + 1} --end-time {NOW}'
    assert run(cmd, '') == 0
    result = json.loads(capsys.readouterr().out)
    assert result['data'] == []
    assert not result['remainingWindows']
    assert len(api.calls) == 1


def test_settled_cursor(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    first = OPEN - HOUR + 39
    api.reply(META, [RATE | {'time': first}, RATE])
    cmd = PERP + RATES + f' --limit 1 --start-time {OPEN - HOUR} --end-time {NOW}'
    assert run(cmd, '') == 0
    assert api.body()['endTime'] == NOW - 1
    result = json.loads(capsys.readouterr().out)
    assert result['data'][0]['fundingTime'] == first
    assert result['remainingWindows'] == [{'startMs': first + 1, 'endMs': NOW}]
    assert result['missingIntervals'] == 0
    api.reply(META, [RATE | {'time': NOW}])
    assert run(cmd, '') == 1
