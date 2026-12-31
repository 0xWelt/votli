import json

import pytest

from votli import VENUES

from tests import test_bitget, test_bybit
from tests.helpers import run
from tests.public import SYMBOLS, public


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


@pytest.mark.parametrize('venue', list(VENUES))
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
            'bitget': test_bitget.reply(data),
            'bybit': test_bybit.reply({'category': 'linear', 'symbol': symbol, 'list': data}),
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
