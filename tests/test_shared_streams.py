import asyncio
import json
import os
import time
from contextlib import aclosing
from typing import TYPE_CHECKING

import pytest

from votli import OKX, UnsupportedError
from votli.cli import shared
from votli.core import models as m
from votli.core.rest import one, rows

from tests.fixtures.local_service import local_service
from tests.fixtures.streams import Script
from tests.helpers import ID, run


if TYPE_CHECKING:
    from unittest.mock import Mock

    from votli.core.values import Row


pytestmark = pytest.mark.skipif(os.name != 'posix', reason='Local Unix sockets')
ARG = {'channel': 'tickers', 'instId': ID}
ACK = {'id': '1', 'arg': ARG, 'event': 'subscribe'}


def quote(last: str) -> Row:
    return {
        'arg': ARG,
        'data': [
            {
                'instId': ID,
                'instType': 'SWAP',
                'bidPx': '11',
                'askPx': '16',
                'last': last,
                'ts': str(time.time_ns() // 1_000_000),
            }
        ],
    }


def test_one_remote_stream_ending_keeps_other_clients_live(
    monkeypatch: pytest.MonkeyPatch, wire: Mock
) -> None:
    ws = Script()
    ws.install(monkeypatch)

    async def exercise() -> None:
        async with local_service(monkeypatch):
            continuous = shared.watch(
                OKX(), 'market', m.WatchTicker(symbol=ID, follow=True), 'auto'
            )
            second = 'BTC-USDT-SWAP'
            other = ARG | {'instId': second}
            once = shared.watch(
                OKX(), 'market', m.WatchTicker(symbol=(ID, second), max_events=1), 'ws'
            )
            async with aclosing(continuous), aclosing(once):
                ws.push(ACK, quote('12'))
                assert (await anext(continuous))['instId'] == ID
                assert (await ws.request())['args'] == [ARG]
                result = await asyncio.to_thread(
                    shared.query, OKX(), 'market', m.GetTicker(symbol=ID), 'auto'
                )
                assert result is not None
                assert result.final['transport'] == 'ws'
                assert one(rows(result.final['data']))['last'] == '12'
                # An overlapping watch only subscribes to the additional instrument.
                pending = asyncio.create_task(anext(once))
                extra = await ws.request()
                assert extra['args'] == [other]
                ws.push(ACK | {'id': extra['id'], 'arg': other}, quote('13'))
                assert (await anext(continuous))['instId'] == ID
                assert (await asyncio.wait_for(pending, 2))['instId'] == ID
                assert await anext(once, None) is None
                removed = await ws.request()
                assert removed['op'] == 'unsubscribe'
                assert removed['args'] == [other]
                ws.push({'event': 'unsubscribe', 'id': removed['id'], 'arg': other}, quote('14'))
                assert one(rows((await anext(continuous))['data']))['last'] == '14'
                assert ws.sent.empty()
        assert ws.closed == 1

    asyncio.run(exercise())
    assert len(ws.opened) == 1
    wire.connect.assert_not_called()


def test_cli_frames_and_route_rejection(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    ws = Script()
    ws.install(monkeypatch)

    async def exercise() -> None:
        async with local_service(monkeypatch):
            ws.push(ACK, quote('12'))
            assert (
                await asyncio.to_thread(
                    run, 'market watch-ticker --symbol ANTUSDT', '--max-events 1'
                )
                == 0
            )
            event, final = map(json.loads, capsys.readouterr().out.splitlines())
            assert event['instId'] == ID
            assert event['transport'] == 'ws'
            assert final['received'] == 1
            assert final['gaps'] == 0
            assert final['status'] == 'ok'
            denied = shared.watch(OKX(), 'market', m.WatchTicker(symbol=ID), 'rest')
            with pytest.raises(UnsupportedError):
                await anext(denied)

    asyncio.run(exercise())
    assert len(ws.opened) == 1


def test_disconnect_of_quiet_client_releases_subscription(monkeypatch: pytest.MonkeyPatch) -> None:
    ws = Script()
    ws.install(monkeypatch)

    async def exercise() -> None:
        async with local_service(monkeypatch):
            watch = shared.watch(OKX(), 'market', m.WatchTicker(symbol=ID, follow=True), 'auto')
            pending = asyncio.create_task(anext(watch))
            assert (await ws.request())['op'] == 'subscribe'
            pending.cancel()
            with pytest.raises(asyncio.CancelledError):
                await pending
        assert ws.closed == 1

    asyncio.run(exercise())
