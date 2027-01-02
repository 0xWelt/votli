import asyncio
import io
import json
import sys
from typing import TYPE_CHECKING

import pytest

from votli import OKX, UnsupportedError, create_exchange
from votli.core import models as m
from votli.core.errors import InvalidRequestError

from tests.fixtures.streams import Script
from tests.helpers import ID, run


if TYPE_CHECKING:
    from unittest.mock import Mock


ARG = {'channel': 'trades', 'instId': ID}
ACK = {'event': 'subscribe', 'id': '1', 'arg': ARG}
PRINT = {
    'instId': ID,
    'tradeId': '122',
    'px': '10',
    'sz': '0.005',
    'side': 'buy',
    'count': '3',
    'ts': '1789300000000',
}


def test_okx_stream(monkeypatch: pytest.MonkeyPatch, wire: Mock) -> None:
    ws = Script()
    ws.install(monkeypatch)

    async def check() -> None:
        async with OKX() as exchange:
            ws.push(ACK, {'arg': ARG, 'data': [PRINT, PRINT, PRINT | {'tradeId': '123'}]})
            events = [
                event
                async for event in exchange.market.watch_trades(symbol='ANTUSDT', max_events=2)
            ]
            assert [e['instId'] for e in events] == [ID, ID]
            assert events[0]['data'] == [
                {
                    'tradeId': '122',
                    'price': '10',
                    'quantity': '0.005',
                    'count': 3,
                    'takerSide': 'buy',
                    'timestamp': 1789300000000,
                }
            ]
            assert events[1]['data'] != events[0]['data']
            assert events[1]['quantityUnit'] == 'contract'
            assert await ws.request() == {'id': '1', 'op': 'subscribe', 'args': [ARG]}
            assert ws.closed == 1

    asyncio.run(check())
    assert ws.opened == ['wss://ws.okx.com/ws/v5/public']
    wire.credentials.assert_not_called()
    wire.connect.assert_not_called()


def test_watch_cli(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    ws = Script()
    ws.install(monkeypatch)
    ws.push(ACK, {'arg': ARG, 'data': [PRINT]})
    cmd = 'market watch-trades --symbol ' + ID
    assert run(cmd, '') == 0
    event, reply = [json.loads(s) for s in capsys.readouterr().out.splitlines()]
    assert (event['transport'], event['type'], reply['received'], reply['gaps']) == (
        'ws',
        'trade',
        1,
        0,
    )
    assert reply['events'] == []
    ws.push(ACK, {'arg': ARG, 'data': [PRINT]})
    packet = {'id': 'test', 'argv': cmd.split()}
    monkeypatch.setattr(sys, 'stdin', io.StringIO(json.dumps(packet)))
    assert run('session --jsonl', '') == 0
    assert [json.loads(s) for s in capsys.readouterr().out.splitlines()] == [
        {'id': 'test', 'event': event},
        {'id': 'test', 'result': reply},
    ]
    assert ws.closed == 2


def test_missing_or_invalid_stream(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    ws = Script()
    ws.install(monkeypatch)
    cmd = 'market watch-trades --symbol ' + ID
    assert run(cmd, '--duration 1') == 6
    assert json.loads(capsys.readouterr().out)['received'] == 0
    ws.push(ACK, {'arg': ARG, 'data': [PRINT | {'instId': 'ETH-USDT-SWAP'}]})
    assert run(cmd, '') == 1
    assert json.loads(capsys.readouterr().out)['status'] == 'failed'
    assert ws.closed == 2


def test_watch_reject_before_connect(monkeypatch: pytest.MonkeyPatch) -> None:
    ws = Script()
    ws.install(monkeypatch)

    async def check() -> None:
        async with OKX() as exchange:
            with pytest.raises(InvalidRequestError):
                await anext(exchange.market.watch_trades(symbol=ID, follow=True, duration=10))
            with pytest.raises(InvalidRequestError):
                await exchange.execute(m.WatchTrades(symbol=ID))
            with pytest.raises(InvalidRequestError):
                await anext(exchange.market.watch_trades(symbol='BTC-USDT'))
        for product in ('coin_perpetual', 'coin_futures'):
            async with create_exchange('okx', product=product) as venue:
                with pytest.raises(UnsupportedError):
                    await anext(venue.watch(m.WatchTrades(symbol=ID)))

    asyncio.run(check())
    assert not ws.opened
