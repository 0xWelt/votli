"""Native V5 public packets only."""

import asyncio
from typing import TYPE_CHECKING

import pytest

from votli import create_exchange
from votli.core.events import Exit
from votli.core.rest import one, rows

from tests.fixtures import bybit as fx
from tests.fixtures.streams import Script
from tests.helpers import run
from tests.rest_helpers import Wire


if TYPE_CHECKING:
    from votli.core.values import Row


BTC = fx.SYMBOL
ETH = 'ETHUSDT'
ACK = {'req_id': '1', 'op': 'subscribe', 'success': True}
TS = 1780000000123
PRINT: Row = {
    'T': TS,
    's': BTC,
    'S': 'Buy',
    'v': '0.2',
    'p': '12.3',
    'i': 'abc-123',
    'BT': False,
    'seq': 5,
}


def setup(monkeypatch: pytest.MonkeyPatch, *items: Row) -> Script:
    rest = Wire(monkeypatch, 'bybit', 'api.bybit.com')
    rest.reply(*(fx.page(item) for item in items or (fx.PRODUCT,)))
    ws = Script()
    ws.install(monkeypatch)
    return ws


def packet(channel: str, symbol: str, data: object) -> Row:
    return {'topic': channel + '.' + symbol, 'type': 'snapshot', 'ts': TS, 'data': data}


def test_trade_packets_and_multi_target(monkeypatch: pytest.MonkeyPatch) -> None:
    ws = setup(monkeypatch, fx.PRODUCT, fx.PRODUCT | {'symbol': ETH, 'baseCoin': 'ETH'})
    ws.push(
        packet('publicTrade', BTC, [PRINT, PRINT, PRINT | {'i': 'second'}]),
        ACK,
        packet('publicTrade', ETH, [PRINT | {'s': ETH, 'BT': True}]),
    )

    async def check() -> None:
        async with create_exchange('bybit') as ex:
            stream = ex.market.watch_trades(symbol=(BTC, ETH), follow=True)
            first = await anext(stream)
            assert first['quantityUnit'] == 'base'
            assert one(rows(first['data']))['takerSide'] == 'buy'
            assert one(rows((await anext(stream))['data']))['tradeId'] == 'second'
            last = await anext(stream)
            assert last['instId'] == ETH
            assert one(rows(last['data']))['blockTrade'] is True
            assert await ws.request() == {
                'req_id': '1',
                'op': 'subscribe',
                'args': ['publicTrade.BTCUSDT', 'publicTrade.ETHUSDT'],
            }
            await stream.aclose()

    asyncio.run(check())
    assert ws.opened == ['wss://stream.bybit.com/v5/public/linear']


@pytest.mark.parametrize('denied', [True, False])
def test_trade_scope(monkeypatch: pytest.MonkeyPatch, denied: bool) -> None:
    ws = setup(monkeypatch)
    if denied:
        ws.push(packet('publicTrade', BTC, [PRINT]), ACK | {'success': False})
    else:
        ws.push(ACK, packet('publicTrade', BTC, [PRINT | {'s': ETH}]))
    assert run(fx.PREFIX + 'market watch-trades --symbol ' + BTC, '--duration 2') == Exit.FAILED


def test_trade_rejects_other_product(monkeypatch: pytest.MonkeyPatch) -> None:
    ws = setup(monkeypatch, fx.PRODUCT | {'contractType': 'LinearFutures'})
    assert run(fx.PREFIX + 'market watch-trades --symbol ' + BTC, '') == Exit.UNSUPPORTED
    assert not ws.opened
