import json

import pytest

from votli.exchanges.binance.futures_streams import aggregate

from tests.fixtures.binance import product
from tests.fixtures.streams import Script
from tests.helpers import run
from tests.rest_helpers import Wire


BASE = {
    'e': 'aggTrade',
    's': 'BTCUSDT',
    'E': 1789200000000,
    'T': 1789200000000,
    'p': '10',
    'q': '2',
    'nq': '1',
    'm': True,
    'a': 53,
    'f': 71,
    'l': 74,
    'st': 1,
}


def test_native_aggregate_ids_per_symbol(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    api = Wire(monkeypatch, 'binance', 'fapi.binance.com')
    api.reply({'symbols': [product(), product('ETHUSDT')]})
    ws = Script()
    ws.install(monkeypatch)
    btc = {'stream': 'btcusdt@aggTrade', 'data': BASE}
    eth = {'stream': 'ethusdt@aggTrade', 'data': BASE | {'s': 'ETHUSDT', 'm': False}}
    ws.push({'id': 1, 'result': None}, btc, btc, eth)
    assert (
        run(
            '--venue binance market watch-trades --symbol BTCUSDT --symbol ETHUSDT',
            '--duration 2 --max-events 2',
        )
        == 0
    )
    a, b, final = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert final['received'] == 2
    assert a['quantityUnit'] == 'base'
    assert b['baseUnit'] == 'ETH'
    item = a['data'][0]
    assert (item['quantity'], item['quantityExcludingRpi']) == ('2', '1')
    assert (item['tradeId'], item['firstTradeId'], item['lastTradeId']) == ('53', '71', '74')
    assert (item['takerSide'], b['data'][0]['takerSide']) == ('sell', 'buy')
    assert item['aggregation'] == 'aggTrade'
    assert 'count' not in item
    assert ws.sent.get_nowait()['params'] == ['btcusdt@aggTrade', 'ethusdt@aggTrade']
    assert len(api.calls) == 1


@pytest.mark.parametrize(
    'change', [{'m': 1}, {'nq': '3'}, {'l': 70}, {'a': True}, {'st': 2}, {'s': 'ETHUSDT'}]
)
def test_reject_invalid_aggregate(change: dict[str, object]) -> None:
    with pytest.raises(ValueError, match=r'.+'):
        aggregate('BTCUSDT', BASE | change)
