import json

import pytest

from tests import test_bitget, test_bybit
from tests.helpers import run
from tests.public import SYMBOLS, public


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
            'bybit': test_bybit.page(common | {'fundingRateTimestamp': str(MS)}),
            'bitget': test_bitget.reply([common | {'nextUpdate': str(MS)}]),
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
