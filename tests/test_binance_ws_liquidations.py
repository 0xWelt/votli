import json

import pytest

from votli.exchanges.binance.futures_streams import forced_order

from tests.fixtures.binance import product
from tests.fixtures.streams import Script
from tests.helpers import run
from tests.rest_helpers import Wire


CMD = '--venue binance market watch-liquidations'
ORDER = {
    's': 'BTCUSDT',
    'ps': 'BTCUSDT',
    'st': 1,
    'S': 'SELL',
    'q': '5',
    'p': '95',
    'ap': '98',
    'X': 'FILLED',
    'l': '2',
    'z': '5',
    'T': 1789200000000,
}


def event(topic: str, symbol: str) -> dict[str, object]:
    return {
        'stream': topic,
        'data': {'e': 'forceOrder', 'E': 1789200000001, 'o': ORDER | {'s': symbol, 'ps': symbol}},
    }


@pytest.mark.parametrize('scope', ['all', 'symbol'])
def test_native_scope(
    scope: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    api = Wire(monkeypatch, 'binance', 'fapi.binance.com')
    api.reply({'symbols': [product()]})
    ws = Script()
    ws.install(monkeypatch)
    topic = '!forceOrder@arr' if scope == 'all' else 'btcusdt@forceOrder'
    ws.push({'id': 1, 'result': None})
    if scope == 'all':
        ws.push(event(topic, 'BTCUSDC'), event(topic, 'BTCUSDT_271231'))
    ws.push(event(topic, 'BTCUSDT'))
    assert (
        run(CMD, '--duration 2 --max-events 1' + (' --symbol BTCUSDT' if scope == 'symbol' else ''))
        == 0
    )
    item, end = [json.loads(s) for s in capsys.readouterr().out.splitlines()]
    assert end['received'] == 1
    assert item['nativeScope'] == scope
    assert item['sampled']
    assert item['quantityUnit'] == 'base'
    value = item['data'][0]
    assert (value['quantity'], value['lastFillQuantity'], value['filledQuantity']) == (
        '5',
        '2',
        '5',
    )
    assert (value['price'], value['averagePrice']) == ('95', '98')
    assert ws.sent.get_nowait()['params'] == [topic]
    assert len(api.calls) == int(scope == 'symbol')


@pytest.mark.parametrize(
    'change', [{'S': 'long'}, {'l': '6'}, {'q': '2'}, {'ap': '0'}, {'T': None}]
)
def test_invalid_forced_order(change: dict[str, object]) -> None:
    with pytest.raises(ValueError, match=r'.+'):
        forced_order(ORDER | change)
