import json
from typing import TYPE_CHECKING

import pytest

from votli import create_exchange
from votli.core import models as m
from votli.core.streams import Ack
from votli.exchanges.binance import streams

from tests.fixtures import spot as fx
from tests.fixtures.streams import Script
from tests.helpers import run
from tests.rest_helpers import Wire


if TYPE_CHECKING:
    from unittest.mock import Mock


PRINT = {
    's': 'BTCUSDT',
    'e': 'trade',
    'p': '45.10',
    'q': '0.01',
    't': 999,
    'T': 1789200000000,
    'm': False,
}


def test_native_cash_stream(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], wire: Mock
) -> None:
    api = Wire(monkeypatch, 'binance', fx.ORIGINS['binance'])
    api.reply(fx.product('binance'))
    ws = Script()
    ws.install(monkeypatch)
    ws.push(
        {'result': None, 'id': 1},
        PRINT | {'s': 'ETHUSDT'},
        PRINT,
        PRINT,
        PRINT | {'t': 1000, 'm': True},
    )
    assert run(fx.prefix('binance') + 'market watch-trades --symbol BTCUSDT', '--max-events 2') == 0
    a, b, final = [json.loads(s) for s in capsys.readouterr().out.splitlines()]
    assert [r['data'][0]['takerSide'] for r in [a, b]] == ['buy', 'sell']
    assert a['data'][0]['tradeId'] == '999'
    assert a['data'][0]['quantity'] == '0.01'
    assert (a['quantityUnit'], a['baseUnit'], a['quoteUnit']) == ('base', 'BTC', 'USDT')
    assert final['received'] == 2
    assert ws.sent.get_nowait() == {'method': 'SUBSCRIBE', 'params': ['btcusdt@trade'], 'id': 1}
    assert ws.opened == ['wss://stream.binance.com:443/ws']
    assert len(api.calls) == 1
    assert 'exchangeInfo' in api.calls[0][1]
    assert not create_exchange('binance').capabilities.supports(m.WatchTrades)
    wire.credentials.assert_not_called()


def test_binance_spot_control() -> None:
    channel = streams.SPOT
    assert channel.decode('{"id":1,"result":null}') == Ack('1')
    assert channel.decode('{"id":1,"code":2}') == Ack('1', accepted=False)
    assert channel.decode('{"id":0,"result":["btcusdt@trade"]}') is None
    with pytest.raises(ValueError, match='Duplicate response'):
        channel.decode('{"id":1,"id":2,"result":null}')
    with pytest.raises(ValueError, match='Invalid spot trade'):
        streams.parse_trade(m.GetRecentTrades(symbol='BTCUSDT'), PRINT | {'m': 1})
