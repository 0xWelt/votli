import json

import pytest

from votli.exchanges.binance.futures_streams import native_bar

from tests.fixtures.binance import product
from tests.fixtures.streams import Script
from tests.helpers import run
from tests.rest_helpers import Wire


SYMBOL = 'BTCUSDT'
START = 1789200000000
BAR = {
    's': SYMBOL,
    'i': '1m',
    't': START,
    'T': START + 59999,
    'o': '5',
    'h': '10',
    'l': '1',
    'c': '6',
    'v': '19',
    'q': '130',
    'x': False,
}


def update(offset: int, **changes: object) -> dict[str, object]:
    return {'e': 'kline', 's': SYMBOL, 'E': START + offset, 'k': BAR | changes}


def test_native_bar_revisions(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    api = Wire(monkeypatch, 'binance', 'fapi.binance.com')
    api.reply({'symbols': [product()]})
    ws = Script()
    ws.install(monkeypatch)
    topic = 'btcusdt@kline_1m'
    events = [update(2), update(5), update(3, c='7'), update(60000, x=True, c='8')]
    ws.push({'id': 1, 'result': None}, *({'stream': topic, 'data': v} for v in events))
    assert (
        run(
            '--venue binance market watch-candles --symbol BTCUSDT',
            '--interval 1m --max-events 2 --duration 2',
        )
        == 0
    )
    first, last, end = [json.loads(s) for s in capsys.readouterr().out.splitlines()]
    assert not first['data'][0]['closed']
    assert last['data'][0]['closed']
    assert last['data'][0]['close'] == '8'
    assert last['data'][0]['volume'] == '19'
    assert last['data'][0]['quoteVolume'] == '130'
    assert end['received'] == 2
    assert ws.sent.get_nowait()['params'] == [topic]


@pytest.mark.parametrize(
    'change', [{'i': '1M'}, {'x': '0'}, {'s': 'ETHUSDT'}, {'T': START + 60000}, {'v': '-1'}]
)
def test_bad_bar(change: dict[str, object]) -> None:
    with pytest.raises(ValueError, match=r'.+'):
        native_bar(update(1, **change), SYMBOL, '1m')


def test_month_uses_native_calendar_boundaries() -> None:
    first = 1706745600000
    final = 1709251200000 - 1
    message = update(0, t=first, T=final, i='1M')
    assert native_bar(message, SYMBOL, '1M')['openTime'] == first
    with pytest.raises(ValueError, match='UTC month'):
        native_bar(update(0, t=first + 1, T=final, i='1M'), SYMBOL, '1M')
