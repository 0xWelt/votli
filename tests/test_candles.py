import asyncio
import json

import pytest

from votli import UnsupportedError, create_exchange
from votli.core import models as m

from tests.fixtures import bitget, bybit, spot
from tests.fixtures.public import SYMBOLS, public
from tests.helpers import run
from tests.rest_helpers import Wire


START = 1700000000000


def raw(venue: str, ms: int) -> object:
    item = [str(ms), '21', '24', '20', '23', '7.5']
    if venue == 'okx':
        return [*item, '0.25', '158', '0']
    if venue == 'binance':
        return [*item, ms + 59999, '158', 1, '0', '0', '0']
    if venue == 'gate':
        return {
            't': ms // 1000,
            'o': '21',
            'h': '24',
            'l': '20',
            'c': '23',
            'v': '7.5',
            'sum': '158',
        }
    return [*item, '158']


@pytest.mark.parametrize('venue', list(SYMBOLS))
def test_candles(
    venue: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    symbol = SYMBOLS[venue]
    api = public(monkeypatch, venue)
    data = [raw(venue, i) for i in (START + 86400000, START)]
    api.reply(
        {
            'okx': {'code': '0', 'data': data},
            'binance': data,
            'gate': data,
            'bitget': bitget.reply(data),
            'bybit': bybit.reply({'category': 'linear', 'symbol': symbol, 'list': data}),
        }[venue]
    )
    cmd = f'--venue {venue} market get-candles --symbol {symbol} --interval 1d --limit 2'
    assert run(cmd, '') == 0
    result = json.loads(capsys.readouterr().out)
    assert [i['openTime'] for i in result['data']] == [START, START + 86400000]
    assert result['data'][0] == {
        'openTime': START,
        'open': '21',
        'high': '24',
        'low': '20',
        'close': '23',
        'volume': '7.5',
        'quoteVolume': '158',
        'closed': False if venue == 'okx' else None,
    }
    assert result['quoteUnit'] == 'USDT'
    name = {'okx': 'bar', 'bitget': 'granularity'}.get(venue, 'interval')
    assert api.params()[name] == [
        {'bybit': 'D', 'okx': '1Dutc', 'bitget': '1Dutc'}.get(venue, '1d')
    ]
    assert api.params()['limit'] == ['2']
    assert run(cmd.replace('1d', 'nope'), '') == 3
    assert run(cmd.replace('--limit 2', '--limit 2001'), '') == 3
    assert len(api.calls) == 2


@pytest.mark.parametrize(
    'bad',
    [
        [raw('binance', START)] * 2,
        [[START, '20', '10', '10', '20', '1', '2', '3']],
        [[START, '1']],
        None,
    ],
)
def test_inconsistent_bars(bad: object, monkeypatch: pytest.MonkeyPatch) -> None:
    api = public(monkeypatch, 'binance')
    api.reply(bad)
    assert run('--venue binance market get-candles --symbol BTCUSDT', '') == 1


HOUR = 3_600_000
END = START + 4 * HOUR
BOUNDS = f' --start-time {START} --end-time {END}'


@pytest.mark.parametrize(
    ('venue', 'low', 'high', 'first'),
    [
        ('binance', 'startTime', 'endTime', 0),
        ('bybit', 'start', 'end', 2),
        ('okx', 'before', 'after', 2),
    ],
)
def test_opposite_pages(
    venue: str,
    low: str,
    high: str,
    first: int,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    symbol = SYMBOLS[venue]
    cmd = f'--venue {venue} market get-candles --symbol {symbol} --limit 2'
    seen = []
    window = BOUNDS
    for offset in [first, 2 - first]:
        api = public(monkeypatch, venue)
        items = [raw(venue, START + (offset + i) * HOUR) for i in (1, 0)]
        api.reply(
            {
                'binance': items,
                'bybit': bybit.reply({'category': 'linear', 'symbol': symbol, 'list': items}),
                'okx': {'code': '0', 'data': items},
            }[venue]
        )
        assert run(cmd + window, '') == 0
        result = json.loads(capsys.readouterr().out)
        assert result['count'] == 2
        assert result['missingIntervals'] == 0
        assert api.params()[low] == [str(result['startMs'] - int(venue == 'okx'))]
        assert api.params()[high] == [str(result['endMs'] - int(venue != 'okx'))]
        if venue == 'okx':
            assert '/market/history-candles?' in api.calls[-1][1]
            assert result['includesOpenCandle']
        seen.extend(i['openTime'] for i in result['data'])
        assert result['possiblyTruncated'] == (offset == first)
        if offset == first:
            (bounds,) = result['remainingWindows']
            window = f' --start-time {bounds["startMs"]} --end-time {bounds["endMs"]}'
        else:
            assert not result['remainingWindows']
    assert sorted(seen) == [START + i * HOUR for i in range(4)]


def test_unconfirmed_and_gap(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr('time.time_ns', lambda: (END - 1) * 1_000_000)
    api = public(monkeypatch, 'binance')
    api.reply([raw('binance', START), raw('binance', END - HOUR)])
    assert run('--venue binance market get-candles --symbol BTCUSDT' + BOUNDS, '') == 0
    result = json.loads(capsys.readouterr().out)
    assert result['missingIntervals'] == 2
    assert result['includesOpenCandle']
    assert [item['intervalElapsed'] for item in result['data']] == [True, False]
    assert all(item['closed'] is None for item in result['data'])
    assert not result['remainingWindows']


@pytest.mark.parametrize('bad', [START - 1, END, START + 1, START])
def test_invalid_opening(bad: int, monkeypatch: pytest.MonkeyPatch) -> None:
    api = public(monkeypatch, 'binance')
    api.reply([raw('binance', START), raw('binance', bad)])
    assert run('--venue binance market get-candles --symbol BTCUSDT' + BOUNDS, '') == 1


@pytest.mark.parametrize(
    'window',
    [
        f' --start-time {START}',
        f' --end-time {END}',
        f' --start-time {START} --end-time {START}',
        f' --start-time {START // 1000} --end-time {END}',
        f' --start-time {START} --end-time {START + 201 * 86400000}',
    ],
)
def test_bad_period(window: str, monkeypatch: pytest.MonkeyPatch) -> None:
    api = public(monkeypatch, 'binance')
    with pytest.raises(SystemExit) as err:
        run(
            '--venue binance --product coin_perpetual market get-candles --symbol BTCUSD_PERP'
            + window,
            '',
        )
    assert err.value.code == 2
    assert not api.calls


def test_recent_only_does_not_drop_python_bounds() -> None:
    async def check() -> None:
        async with create_exchange('kraken', product='spot') as ex:
            assert not ex.capabilities.visible(m.GetCandles, 'start_time')
            assert not ex.capabilities.describe()['candle_window']
            with pytest.raises(UnsupportedError):
                await ex.market.get_candles(symbol='XBTUSD', start_time=START, end_time=END)

    asyncio.run(check())


def test_sparse_time_page(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # 00:00 UTC, January 1, 2024. The request starts inside a bucket.
    start = 1704067200000
    cmd = f'--venue gate market get-candles --symbol {SYMBOLS["gate"]} --limit 2 --start-time {start + 1} --end-time {start + 4 * HOUR}'
    api = public(monkeypatch, 'gate')
    api.reply([])
    assert run(cmd, '') == 0
    result = json.loads(capsys.readouterr().out)
    assert result['missingIntervals'] == 2
    assert result['remainingWindows'] == [{'startMs': start + 3 * HOUR, 'endMs': start + 4 * HOUR}]
    assert 'limit' not in api.params()
    assert api.params()['from'] == [str((start + HOUR) // 1000)]
    assert api.params()['to'] == [str((start + 3 * HOUR) // 1000 - 1)]
    assert api.calls[-1][2]['X-Gate-Size-Decimal'] == '1'
    for invalid in [start, start + HOUR + 1000, start + 3 * HOUR]:
        api = public(monkeypatch, 'gate')
        api.reply([raw('gate', invalid)])
        assert run(cmd, '') == 1


@pytest.mark.parametrize('cash', [True, False])
@pytest.mark.parametrize('live', [True, False])
def test_bitget_interval_selection(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], *, cash: bool, live: bool
) -> None:
    start = 1704067200000
    end = start + 2 * HOUR
    now = end - 1 if live else end
    monkeypatch.setattr('time.time_ns', lambda: now * 1000000)
    if cash:
        api = Wire(monkeypatch, 'bitget', 'api.bitget.com')
        api.reply(spot.product('bitget'))
    else:
        api = public(monkeypatch, 'bitget')
    data = [raw('bitget', start)]
    if cash and not live:
        data.insert(0, raw('bitget', start - HOUR))
    api.reply(bitget.reply(data))
    cmd = spot.prefix('bitget') if cash else '--venue bitget '
    assert (
        run(cmd + f'market get-candles --symbol BTCUSDT --start-time {start} --end-time {end}', '')
        == 0
    )
    output = json.loads(capsys.readouterr().out)
    assert output['count'] == 1
    assert output['missingIntervals'] == 1
    assert ('market/history-candles?' in api.calls[-1][1]) != live
    params = api.params()
    assert params['limit'] == ['2']
    assert params['endTime'] == [str(end - int(live))]
    assert params.get('startTime') == ([str(start)] if live or not cash else None)
    assert ('productType' in params) != cash


@pytest.mark.parametrize(
    ('interval', 'count', 'duration'), [('1h', 200, 200 * HOUR), ('1w', 12, 12 * 7 * 24 * HOUR)]
)
def test_bitget_history_caps(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    interval: str,
    count: int,
    duration: int,
) -> None:
    start = 1704067200000
    end = start + 400 * 24 * HOUR
    api = public(monkeypatch, 'bitget')
    api.reply(bitget.reply([]))
    cmd = f'--venue bitget market get-candles --symbol BTCUSDT --interval {interval} --start-time {start} --end-time {end} --limit 1000'
    assert run(cmd, '') == 0
    assert api.params()['limit'] == [str(count)]
    assert json.loads(capsys.readouterr().out)['remainingWindows'] == [
        {'startMs': start + duration, 'endMs': end}
    ]
