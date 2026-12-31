import json

import pytest

from tests import test_bitget, test_bybit
from tests.helpers import ID, run
from tests.public import SYMBOLS, public


@pytest.mark.parametrize('venue', list(SYMBOLS))
@pytest.mark.parametrize('source', ['mark', 'index'])
def test_exact_source(
    venue: str, source: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    api = public(monkeypatch, venue)
    symbol = SYMBOLS[venue]
    stamp = '1700000000000'
    quote: dict[str, object] = {
        'symbol': symbol,
        'last': '123',
        'markPrice': '21.10',
        'indexPrice': '22.20',
    }
    api.reply(
        {
            'okx': {
                'code': '0',
                'data': [
                    {
                        'instId': ID if source == 'mark' else ID.removesuffix('-SWAP'),
                        'markPx': '21.10',
                        'idxPx': '22.20',
                        'ts': stamp,
                        'instType': 'SWAP',
                    }
                ],
            },
            'binance': quote | {'time': int(stamp)},
            'bybit': test_bybit.page(quote),
            'bitget': test_bitget.reply([quote | {'ts': stamp}]),
            'gate': [
                {
                    'contract': symbol,
                    'mark_price': '21.10',
                    'index_price': '22.20',
                    'cur_time': int(stamp),
                }
            ],
        }[venue]
    )
    assert run(f'--venue {venue} market get-{source}-price --symbol {symbol}', '') == 0
    result = json.loads(capsys.readouterr().out)['data'][0]
    assert result['source'] == source
    assert result['price'] == ('21.10' if source == 'mark' else '22.20')
    assert result['timestamp'] == (None if venue == 'bybit' else int(stamp))
    assert result['receivedAt'] > 0
    assert all(c[0] == 'GET' for c in api.calls)
    if venue == 'okx':
        assert api.params()['instId'] == [ID if source == 'mark' else ID.removesuffix('-SWAP')]


@pytest.mark.parametrize(
    'invalid',
    [
        {'indexPrice': '0'},
        {'indexPrice': 'NaN'},
        {'symbol': 'OTHERUSDT'},
        {'time': '1234'},
        {'indexPrice': None},
    ],
)
def test_no_fallback(monkeypatch: pytest.MonkeyPatch, invalid: dict[str, object]) -> None:
    api = public(monkeypatch, 'binance')
    api.reply(
        {'symbol': 'BTCUSDT', 'time': 1700000000000, 'markPrice': '999', 'indexPrice': '123'}
        | invalid
    )
    assert run('--venue binance market get-index-price --symbol BTCUSDT', '') == 1
    assert len(api.calls) == 2
