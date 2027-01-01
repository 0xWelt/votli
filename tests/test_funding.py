import json

import pytest

from tests.fixtures import bitget, bybit
from tests.fixtures.public import SYMBOLS, public
from tests.helpers import run


MS = 1700000000000


@pytest.mark.parametrize('venue', list(SYMBOLS))
@pytest.mark.parametrize('history', [False, True])
def test_funding(
    venue: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    *,
    history: bool,
) -> None:
    symbol = SYMBOLS[venue]
    wire = public(monkeypatch, venue)
    common = {'symbol': symbol, 'fundingRate': '-0.00012', 'fundingTime': MS, 'nextFundingTime': MS}
    wire.reply(
        {
            'okx': {
                'code': '0',
                'data': [
                    {
                        'instId': symbol,
                        'instType': 'SWAP',
                        'fundingRate': '0' if history else '-0.00012',
                        'realizedRate': '-0.00012',
                        'fundingTime': str(MS),
                        'nextFundingTime': str(MS + 10000),
                    }
                ],
            },
            'binance': [common]
            if history
            else common | {'lastFundingRate': '-0.00012', 'fundingRate': '0'},
            'bybit': bybit.page(common | {'fundingRateTimestamp': str(MS)}),
            'bitget': bitget.reply([common | {'nextUpdate': str(MS)}]),
            'gate': [{'r': '-0.00012', 't': MS // 1000}]
            if history
            else {'name': symbol, 'funding_rate': '-0.00012', 'funding_next_apply': MS // 1000},
        }[venue]
    )
    cmd = 'get-funding-rate-history' if history else 'get-funding-rate'
    assert run(f'--venue {venue} market {cmd} --symbol {symbol}', '') == 0
    entry = json.loads(capsys.readouterr().out)['data'][0]
    assert entry['rate'] == '-0.00012'
    assert entry['kind'] == (
        'settled' if history else 'latest' if venue == 'binance' else 'current'
    )
    assert entry['fundingTime' if history else 'nextFundingTime'] == MS
    if history:
        assert wire.params()['pageSize' if venue == 'bitget' else 'limit'] == ['20']


@pytest.mark.parametrize(
    'bad',
    [
        {'symbol': 'OTHERUSDT'},
        {'fundingTime': '123'},
        {'fundingRate': '--3'},
        {'fundingRate': 'NaN'},
        {'fundingTime': MS},
    ],
)
def test_bad_history(bad: dict[str, object], monkeypatch: pytest.MonkeyPatch) -> None:
    api = public(monkeypatch, 'binance')
    item = {'symbol': 'BTCUSDT', 'fundingTime': MS, 'fundingRate': '0'}
    api.reply([item, item | {'fundingTime': MS + 10000} | bad])
    assert run('--venue binance market get-funding-rate-history --symbol BTCUSDT', '') == 1


def test_sorted_history(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    api = public(monkeypatch, 'gate')
    api.reply([{'r': '0', 't': MS // 1000}, {'r': '0.01', 't': MS // 1000 - 100}])
    cmd = '--venue gate market get-funding-rate-history --symbol ETH_USDT'
    assert run(cmd, '') == 0
    assert [r['rate'] for r in json.loads(capsys.readouterr().out)['data']] == ['0.01', '0']
    assert run(cmd + ' --limit 101', '') == 3
    assert len(api.calls) == 2


@pytest.mark.parametrize('venue', ['binance', 'bybit', 'okx'])
def test_settlement_window(
    venue: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    symbol = SYMBOLS[venue]
    wire = public(monkeypatch, venue)
    times = [MS + 5432, MS + 1]
    common: list[dict[str, object]] = [
        {'symbol': symbol, 'fundingRate': '0.001', 'fundingTime': t} for t in times
    ]
    wire.reply(
        {
            'okx': {
                'code': '0',
                'data': [
                    i | {'instId': symbol, 'instType': 'SWAP', 'realizedRate': '-0.0123'}
                    for i in common
                ],
            },
            'binance': common,
            'bybit': bybit.page(
                *(i | {'fundingRateTimestamp': str(i['fundingTime'])} for i in common)
            ),
        }[venue]
    )
    cmd = f'--venue {venue} market get-funding-rate-history --symbol {symbol} --limit 2'
    assert run(cmd + f' --start-time {MS} --end-time {MS + 7000}', '') == 0
    params = wire.params()
    if venue == 'okx':
        assert params['before'] == [str(MS - 1)]
        assert params['after'] == [str(MS + 7000)]
    else:
        assert params['startTime'] == [str(MS)]
        assert params['endTime'] == [str(MS + 6999)]
    result = json.loads(capsys.readouterr().out)
    assert result['count'] == 2
    assert result['possiblyTruncated']
    assert [row['fundingTime'] for row in result['data']] == times[::-1]
    assert result['data'][0]['rate'] == ('-0.0123' if venue == 'okx' else '0.001')
    assert result['remainingWindows'] == [
        {'startMs': MS, 'endMs': MS + 1},
        {'startMs': MS + 5433, 'endMs': MS + 7000},
    ]


@pytest.mark.parametrize('times', [[MS - 1], [MS + 100], [MS, MS], [], [MS], [MS + 99]])
def test_funding_edges(
    times: list[int], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    wire = public(monkeypatch, 'binance')
    wire.reply([{'symbol': 'BTCUSDT', 'fundingRate': '0', 'fundingTime': t} for t in times])
    ok = times in ([], [MS], [MS + 99])
    cmd = f'--venue binance market get-funding-rate-history --symbol BTCUSDT --start-time {MS} --end-time {MS + 100}'
    assert run(cmd, '') == (0 if ok else 1)
    if ok:
        assert not json.loads(capsys.readouterr().out)['possiblyTruncated']


@pytest.mark.parametrize(
    'args',
    [
        f'get-funding-rate --start-time {MS} --end-time {MS + 1}',
        f'get-funding-rate-history --start-time {MS}',
    ],
)
def test_no_silent_funding_fallback(args: str, monkeypatch: pytest.MonkeyPatch) -> None:
    wire = public(monkeypatch, 'bybit')
    with pytest.raises(SystemExit) as error:
        run(f'--venue bybit market {args} --symbol BTCUSDT', '')
    assert error.value.code == 2
    assert not wire.calls


def test_gate_exclusive_seconds(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    api = public(monkeypatch, 'gate')
    api.reply([{'t': MS // 1000 + 1, 'r': '-0.0002'}])
    cmd = f'--venue gate market get-funding-rate-history --symbol {SYMBOLS["gate"]} --start-time {MS + 1}'
    assert run(cmd + f' --end-time {MS + 1001}', '') == 0
    assert api.params()['from'] == [str(MS // 1000 + 1)]
    assert api.params()['to'] == [str(MS // 1000 + 2)]
    assert json.loads(capsys.readouterr().out)['data'][0]['fundingTime'] == MS + 1000
    api = public(monkeypatch, 'gate')
    assert run(cmd + f' --end-time {MS + 1000}', '') == 0
    assert not json.loads(capsys.readouterr().out)['data']
    assert len(api.calls) == 1
