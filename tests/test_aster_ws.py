"""Aster V3 combined streams with synthetic product catalogs."""

import json
from typing import TYPE_CHECKING

import pytest

from votli.core.events import Exit
from votli.exchanges.aster import streams

from tests.fixtures import aster as fx
from tests.fixtures.streams import Script
from tests.helpers import run


if TYPE_CHECKING:
    from votli.core.values import Row

ACK = {'id': 1, 'result': None}
BTC = fx.SYMBOL
ETH = 'ETHUSDT'
USDC = 'BTCUSDC'
USDC_PREFIX = '--venue aster --product usdc_perpetual '
TRADE: Row = {
    'e': 'aggTrade',
    's': BTC,
    'E': fx.TIME,
    'T': fx.TIME - 10,
    'a': 28,
    'p': '1000.25',
    'q': '0.002',
    'f': 70,
    'l': 72,
    'm': True,
}


def setup(monkeypatch: pytest.MonkeyPatch, *, cash: bool = False) -> Script:
    api = fx.connect(monkeypatch, cash=cash)
    btc = fx.product(cash=cash)
    items = [btc, btc | {'symbol': ETH, 'baseAsset': 'ETH'}]
    if not cash:
        items.append(btc | {'symbol': USDC, 'quoteAsset': 'USDC', 'marginAsset': 'USDC'})
    api.reply({'symbols': items})
    ws = Script()
    ws.install(monkeypatch)
    return ws


def packet(channel: str, data: Row, symbol: str = BTC) -> Row:
    return {'stream': symbol.lower() + '@' + channel, 'data': data}


def test_native_group(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    ws = setup(monkeypatch)
    first = packet('aggTrade', TRADE)
    ws.push(first, ACK, first, packet('aggTrade', TRADE | {'s': ETH, 'm': False}, ETH))
    assert (
        run(
            fx.PERP + 'market watch-trades' + fx.ASSET,
            '--symbol ETHUSDT --duration 2 --max-events 2',
        )
        == 0
    )
    a, b, final = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert final['received'] == 2
    assert ws.sent.get_nowait() == {
        'method': 'SUBSCRIBE',
        'id': 1,
        'params': ['btcusdt@aggTrade', 'ethusdt@aggTrade'],
    }
    assert ws.opened == [streams.FUTURES.endpoint]
    assert (a['instId'], b['instId']) == (BTC, ETH)
    assert b['baseUnit'] == 'ETH'
    assert b['data'][0]['takerSide'] == 'buy'
    assert a['data'][0] == {
        'tradeId': '28',
        'firstTradeId': '70',
        'lastTradeId': '72',
        'aggregation': 'aggTrade',
        'price': '1000.25',
        'quantity': '0.002',
        'takerSide': 'sell',
        'timestamp': fx.TIME - 10,
    }


def test_settlement(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    ws = setup(monkeypatch)
    ws.push(ACK, packet('aggTrade', TRADE | {'s': USDC}, USDC))
    assert (
        run(USDC_PREFIX + 'market watch-trades', '--symbol BTCUSDC --duration 2 --max-events 1')
        == 0
    )
    assert json.loads(capsys.readouterr().out.splitlines()[0])['quoteUnit'] == 'USDC'


def test_wrong_product(monkeypatch: pytest.MonkeyPatch) -> None:
    ws = setup(monkeypatch)
    assert run(fx.PERP + 'market watch-trades', '--symbol BTCUSDC') == Exit.UNSUPPORTED
    assert not ws.opened


@pytest.mark.parametrize('change', [{'s': ETH}, {'m': 1}, {'e': 'trade'}, {'f': 77}])
def test_wrong_trade(monkeypatch: pytest.MonkeyPatch, change: Row) -> None:
    ws = setup(monkeypatch)
    ws.push(ACK, packet('aggTrade', TRADE | change))
    assert run(fx.PERP + 'market watch-trades' + fx.ASSET, '--duration 2') == Exit.FAILED


PRINT: Row = {
    'e': 'trade',
    's': BTC,
    'E': fx.TIME,
    'T': fx.TIME - 1,
    't': 71,
    'p': '45.8',
    'q': '2',
    'm': False,
}


def test_spot_print(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    ws = setup(monkeypatch, cash=True)
    ws.push(ACK, packet('trade', PRINT))
    assert run(fx.CASH + 'market watch-trades' + fx.ASSET, '--duration 2 --max-events 1') == 0
    data = json.loads(capsys.readouterr().out.splitlines()[0])['data']
    assert data == [
        {
            'tradeId': '71',
            'price': '45.8',
            'quantity': '2',
            'timestamp': fx.TIME - 1,
            'takerSide': 'buy',
        }
    ]
    assert ws.opened == ['wss://sstream.asterdex.com/stream']
    assert ws.sent.get_nowait()['params'] == ['btcusdt@trade']


def test_spot_reject_aggregate(monkeypatch: pytest.MonkeyPatch) -> None:
    ws = setup(monkeypatch, cash=True)
    ws.push(ACK, packet('trade', TRADE))
    assert run(fx.CASH + 'market watch-trades' + fx.ASSET, '--duration 2') == Exit.FAILED
