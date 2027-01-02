import asyncio
from typing import TYPE_CHECKING

import pytest

from votli.core.errors import RejectedError
from votli.core.streams import Gap, Message
from votli.core.transport import Network, Pool

from tests.fixtures.streams import Demo, Script


if TYPE_CHECKING:
    from unittest.mock import Mock


def test_multiplex_and_release(monkeypatch: pytest.MonkeyPatch, wire: Mock) -> None:
    ws = Script()
    ws.install(monkeypatch)
    protocol = Demo()

    async def check() -> None:
        pool = Pool(Network(frozenset(), streams=(protocol,)))
        try:
            feed = pool.feed(protocol)
            async with feed.listen('a') as first, feed.listen('a') as second:
                sub = await ws.request()
                assert sub == {'key': '1', 'topic': 'a', 'subscribe': True}
                row: dict[str, object] = {'topic': 'a', 'value': 1}
                ws.push({'topic': 'b'}, {'topic': 'a', 'value': 0}, sub, row)
                assert await first.get() == Message('a', row)
                assert await second.get() == Message('a', row)
                async with feed.listen('b') as other:
                    next_sub = await ws.request()
                    assert next_sub['topic'] == 'b'
                    ws.push(next_sub, {'topic': 'b'})
                    assert await other.get() == Message('b', {'topic': 'b'})
                removal = await ws.request()
                assert removal['subscribe'] is False
                assert removal['topic'] == 'b'
                ws.push(removal, TimeoutError(), 'pong', row)
                assert await ws.request() == {'text': 'ping'}
                assert await first.get() == Message('a', row)
                assert ws.closed == 0
            assert feed.task is None
            assert not feed.subscribers
            assert ws.closed == 1
            assert ws.opened == [protocol.endpoint]
        finally:
            await pool.close()

    asyncio.run(check())
    wire.credentials.assert_not_called()


def test_reconnect_reject_and_slow_consumer(monkeypatch: pytest.MonkeyPatch) -> None:
    ws = Script()
    ws.install(monkeypatch)
    protocol = Demo()

    async def check() -> None:
        pool = Pool(Network(frozenset(), streams=(protocol,)))
        try:
            feed = pool.feed(protocol)
            async with feed.listen('a') as slow, feed.listen('a') as fast:
                sub = await ws.request()
                ws.push(sub, {'topic': 'a'}, OSError('offline'))
                assert await slow.get() in (Message('a', {'topic': 'a'}), Gap('disconnected'))
                resub = await ws.request()
                assert resub == sub
                assert await fast.get() == Gap('disconnected')
                assert fast.empty()
                if not slow.empty():
                    assert await slow.get() == Gap('disconnected')
                ws.push(resub)
                for i in range(slow.maxsize + 1):
                    row: dict[str, object] = {'topic': 'a', 'v': i}
                    ws.push(row)
                    assert await fast.get() == Message('a', row)
                assert await slow.get() == Gap('overflow')
                async with feed.listen('b') as failed:
                    ws.push(await ws.request() | {'accepted': False})
                    assert isinstance(await failed.get(), RejectedError)
                ws.push({'topic': 'a'})
                assert await fast.get() == Message('a', {'topic': 'a'})
                assert len(ws.opened) == 2
                await pool.close()
                assert isinstance(await fast.get(), RejectedError)
            assert ws.closed == 2
        finally:
            await pool.close()

    asyncio.run(check())


def test_stream_origin_and_shutdown(monkeypatch: pytest.MonkeyPatch) -> None:
    ws = Script()
    ws.install(monkeypatch)

    async def check() -> None:
        protocols = []
        for endpoint in (
            'ws://example.org/ws',
            'wss://a:b@example.org/ws',
            'wss://example.org:8080',
            'wss://example.org/ws?token=bad',
        ):
            adapter = Demo()
            adapter.endpoint = endpoint
            protocols.append(adapter)
        pool = Pool(Network(frozenset(), streams=tuple(protocols)))
        try:
            for adapter in [*protocols, Demo()]:
                with pytest.raises(ValueError, match='stream origin'):
                    pool.feed(adapter)
        finally:
            await pool.close()

    asyncio.run(check())
    assert not ws.opened
