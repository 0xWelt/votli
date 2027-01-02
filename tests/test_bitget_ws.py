"""Classic V2 public wire fixtures."""

import asyncio
from typing import TYPE_CHECKING

import pytest

from votli import create_exchange
from votli.core.events import Exit
from votli.core.rest import one, rows
from votli.exchanges.bitget import streams

from tests.fixtures import bitget as fx
from tests.fixtures.streams import Script
from tests.helpers import run
from tests.rest_helpers import Wire


if TYPE_CHECKING:
    from votli.core.values import Row


BTC = fx.SYMBOL
ETH = 'ETHUSDT'
TS = '1789300000000'
TRADE: Row = {'tradeId': '88', 'ts': TS, 'price': '12', 'size': '3', 'side': 'sell'}


def setup(monkeypatch: pytest.MonkeyPatch, *products: Row) -> Script:
    rest = Wire(monkeypatch, 'bitget', 'api.bitget.com')
    rest.reply(*(fx.reply([item]) for item in products or (fx.PRODUCT,)))
    ws = Script()
    ws.install(monkeypatch)
    return ws


def arg(channel: str, symbol: str = BTC) -> Row:
    return {'instType': 'USDT-FUTURES', 'channel': channel, 'instId': symbol}


def ack(channel: str, symbol: str = BTC) -> Row:
    return {'event': 'subscribe', 'arg': arg(channel, symbol)}


def packet(channel: str, data: object, symbol: str = BTC, *, action: str = 'snapshot') -> Row:
    return {'action': action, 'arg': arg(channel, symbol), 'data': data, 'ts': int(TS)}


def test_topic_confirmations_and_heartbeat(monkeypatch: pytest.MonkeyPatch) -> None:
    ws = setup(monkeypatch, fx.PRODUCT, fx.PRODUCT | {'symbol': ETH, 'baseCoin': 'ETH'})
    monkeypatch.setattr(streams.PUBLIC, 'ping_interval', 0.02)
    ws.push(ack('trade', ETH), packet('trade', [TRADE, TRADE], ETH, action='update'))

    async def check() -> None:
        async with create_exchange('bitget') as ex:
            stream = ex.market.watch_trades(symbol=(BTC, ETH), follow=True)
            first = asyncio.create_task(anext(stream))
            assert await ws.request() == {
                'op': 'subscribe',
                'args': [arg('trade'), arg('trade', ETH)],
            }
            assert await ws.request() == {'text': 'ping'}
            assert not first.done()
            ws.push('pong', ack('trade'), packet('trade', [TRADE], action='update'))
            eth = await first
            assert eth['instId'] == ETH
            assert one(rows(eth['data']))['takerSide'] == 'sell'
            assert (await anext(stream))['instId'] == BTC
            await stream.aclose()

    asyncio.run(check())
    assert ws.opened == ['wss://ws.bitget.com/v2/ws/public']


@pytest.mark.parametrize('mismatch', [{'instType': 'SPOT'}, {'instId': ETH}, {'channel': 'ticker'}])
def test_ambiguous_ack(monkeypatch: pytest.MonkeyPatch, mismatch: Row) -> None:
    ws = setup(monkeypatch)
    ws.push({'event': 'subscribe', 'arg': arg('trade') | mismatch}, packet('trade', [TRADE]))
    assert run(fx.PREFIX + 'market watch-trades --symbol ' + BTC, '--duration 2') == Exit.FAILED


def test_oversized_request_before_network(monkeypatch: pytest.MonkeyPatch) -> None:
    ws = setup(monkeypatch)
    symbols = ' '.join('--symbol ' + '币' * 30 + str(i) + 'USDT' for i in range(32))
    assert run(fx.PREFIX + 'market watch-trades ' + symbols, '') == Exit.UNSUPPORTED
    assert not ws.opened
