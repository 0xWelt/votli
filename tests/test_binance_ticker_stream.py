import json

import pytest

from votli.core.events import Exit
from votli.exchanges.binance.futures_streams import rolling_ticker

from tests.fixtures.binance import product
from tests.fixtures.streams import Script
from tests.helpers import run
from tests.rest_helpers import Wire


PREFIX = '--venue binance '
SYMBOL = 'BTCUSDT'
TICK = {
    'e': '24hrTicker',
    's': SYMBOL,
    'E': 1789200000000,
    'st': 1,
    'O': 1789113600000,
    'C': 1789200000000,
    'c': '12',
    'o': '10',
    'l': '9',
    'h': '15',
    'v': '102',
    'q': '1150',
}


def test_native_ticker_only(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    api = Wire(monkeypatch, 'binance', 'fapi.binance.com')
    api.reply({'symbols': [product()]})
    ws = Script()
    ws.install(monkeypatch)
    frame = {'stream': 'btcusdt@ticker', 'data': TICK}
    ws.push(
        {'id': 1, 'result': None},
        frame,
        frame,
        frame | {'data': TICK | {'E': 1789200000001, 'c': '13'}},
    )
    assert run(PREFIX + 'market watch-ticker --symbol BTCUSDT', '--max-events 2 --duration 2') == 0
    a, b, final = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert final['received'] == 2
    assert a['data'][0]['last'] == '12'
    assert b['data'][0]['last'] == '13'
    assert a['data'][0]['volume24h'] == '102'
    assert 'bidPx' not in a['data'][0]
    assert 'askPx' not in a['data'][0]
    assert ws.sent.get_nowait()['params'] == ['btcusdt@ticker']
    assert run(PREFIX + '--transport ws market get-ticker --symbol BTCUSDT', '') == Exit.UNSUPPORTED
    assert len(api.calls) == len(ws.opened) == 1


@pytest.mark.parametrize(
    'change', [{'s': 'BTCUSDC'}, {'h': '8'}, {'q': '-1'}, {'O': 1789200000000}, {'C': None}]
)
def test_invalid_ticker(change: dict[str, object]) -> None:
    with pytest.raises(ValueError, match=r'.+'):
        rolling_ticker(SYMBOL, TICK | change)
