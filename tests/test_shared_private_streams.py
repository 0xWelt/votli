"""Account sockets may be kept briefly. Each IPC caller still proves local presence."""

import asyncio
import json
import os
from contextlib import aclosing
from typing import TYPE_CHECKING

import pytest

from votli import OKX, create_exchange
from votli.auth import profiles
from votli.cli import accounts, shared
from votli.core import models as m
from votli.core.rest import one, rows
from votli.core.streams import Feed

from tests.fixtures import kalshi, spot
from tests.fixtures.local_service import local_service
from tests.fixtures.local_terminal import local_terminal
from tests.fixtures.private_streams import ARG, FILLED, LOGIN
from tests.fixtures.streams import Script
from tests.helpers import FAKES, ID, reply, run
from tests.rest_helpers import Wire


if TYPE_CHECKING:
    from unittest.mock import Mock

    from votli.core.values import Row


pytestmark = pytest.mark.skipif(os.name != 'posix', reason='Local Unix sockets')


def test_okx_reuses_login_without_reusing_order_events(
    monkeypatch: pytest.MonkeyPatch, wire: Mock
) -> None:
    ws = Script()
    ws.install(monkeypatch)
    ops = []

    async def control(packet: dict) -> None:
        op = packet['op']
        ops.append(op)
        if op == 'login':
            ws.push(LOGIN)
        else:
            ws.push({'id': packet['id'], 'event': op, 'arg': ARG})
            if op == 'subscribe':
                ws.push({'arg': ARG, 'data': [FILLED | {'ordId': str(90 + ops.count(op))}]})

    monkeypatch.setattr(ws, 'send_json', control)
    wire.http.getresponse.return_value = reply()

    async def exercise() -> None:
        async with local_service(monkeypatch):
            for oid in ('91', '92'):
                with local_terminal(monkeypatch):
                    events = [
                        event
                        async for event in shared.watch(
                            OKX(), 'trade', m.WatchOrders(symbol=ID, max_events=1), 'auto'
                        )
                    ]
                    assert [event['type'] for event in events] == ['snapshot', 'order']
                    assert one(rows(events[1]['data']))['ordId'] == oid
                    assert not any(value in str(events) for value in FAKES)
        assert ops[:4] == ['login', 'subscribe', 'unsubscribe', 'subscribe']
        assert len(ws.opened) == ws.closed == 1

    asyncio.run(exercise())


def test_inactive_private_pool_expires_during_public_use(
    monkeypatch: pytest.MonkeyPatch, wire: Mock
) -> None:
    monkeypatch.setattr(accounts, 'IDLE_SECONDS', 0.06)
    closed = asyncio.Event()
    close = Feed.close

    async def close_feed(self: Feed) -> None:
        await close(self)
        if self.login is not None:
            closed.set()

    monkeypatch.setattr(Feed, 'close', close_feed)
    ws = Script()
    ws.install(monkeypatch)
    wire.http.getresponse.return_value = reply()

    async def exercise() -> None:
        async with local_service(monkeypatch, idle=1):
            with local_terminal(monkeypatch):
                watch = shared.watch(OKX(), 'trade', m.WatchOrders(symbol=ID, follow=True), 'auto')
                ws.push(LOGIN, {'id': '1', 'event': 'subscribe', 'arg': ARG})
                async with aclosing(watch):
                    assert (await anext(watch))['type'] == 'snapshot'
                    with monkeypatch.context() as switched:
                        switched.setattr(profiles, 'selected', lambda _name: ('new', *FAKES[1:]))
                        with pytest.raises(ValueError, match='active account'):
                            await asyncio.to_thread(
                                shared.query,
                                OKX(),
                                'trade',
                                m.GetOrder(symbol=ID, order_id='91'),
                                'auto',
                            )
                await asyncio.wait_for(closed.wait(), 0.8)
                assert ws.closed == 1
                wire.http.getresponse.return_value = reply({'instId': ID, 'last': '14'})
                assert (
                    await asyncio.to_thread(
                        shared.query, OKX(), 'market', m.GetTicker(symbol=ID), 'auto'
                    )
                    is not None
                )

    asyncio.run(exercise())


def test_binance_spot_signed_subscription(monkeypatch: pytest.MonkeyPatch) -> None:
    rest = Wire(monkeypatch, 'binance', spot.ORIGINS['binance'])
    rest.login()
    rest.reply([])
    ws = Script()
    ws.install(monkeypatch)

    async def exercise() -> None:
        async with local_service(monkeypatch):
            with local_terminal(monkeypatch, saved=True):
                watch = shared.watch(
                    create_exchange('binance', product='spot'),
                    'trade',
                    m.WatchOrders(symbol='BTCUSDT', follow=True),
                    'auto',
                )
                async with aclosing(watch):
                    pending = asyncio.create_task(anext(watch))
                    sub = await ws.request()
                    assert sub['method'] == 'userDataStream.subscribe.signature'
                    ws.push({'id': sub['id'], 'status': 200, 'result': {'subscriptionId': 0}})
                    assert (await pending)['type'] == 'snapshot'

    asyncio.run(exercise())
    assert len(ws.opened) == ws.closed == 1


def test_kalshi_authenticated_market_route(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    kalshi.login()
    ws = Script()
    ws.install(monkeypatch)
    quote: Row = kalshi.DATA | {
        'market_ticker': kalshi.SYMBOL,
        'ts_ms': 1789300000000,
        'price_dollars': '0.5',
        'volume_fp': '200',
        'yes_bid_size_fp': '4',
        'yes_ask_size_fp': '7',
        'last_trade_size_fp': '2',
    }

    async def exercise() -> None:
        async with local_service(monkeypatch):
            with local_terminal(monkeypatch, saved=True):
                ws.push(
                    {'id': 1, 'type': 'subscribed', 'msg': {'channel': 'ticker', 'sid': 7}},
                    {'type': 'ticker', 'sid': 7, 'msg': quote},
                )
                assert (
                    await asyncio.to_thread(
                        run,
                        kalshi.PREFIX + 'market watch-ticker' + kalshi.KEY,
                        '--duration 2 --max-events 1',
                    )
                    == 0
                )

    asyncio.run(exercise())
    output = capsys.readouterr().out
    assert 'fake-id' not in output
    update, summary = map(json.loads, output.splitlines())
    assert update['instId'] == kalshi.SYMBOL
    assert summary['received'] == 1
