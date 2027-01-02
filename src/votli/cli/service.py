"""Idle-expiring local exchange pools for standalone CLI reads."""

import asyncio
import json
import socket
import sys
from contextlib import AsyncExitStack, aclosing, suppress
from typing import TYPE_CHECKING

from votli.auth import profiles
from votli.auth.terminal import caller_terminal
from votli.cli import ipc, presence
from votli.cli.shared import Call, Failure
from votli.core import models as m
from votli.core.errors import InvalidRequestError, RejectedError, UnsupportedError
from votli.core.routing import IDLE_SECONDS


if TYPE_CHECKING:
    from votli.core.exchange import Exchange


async def forward(venue: Exchange, request: m.Watch, writer: asyncio.StreamWriter) -> None:
    async with aclosing(venue.watch(request)) as source:
        async for event in source:
            packet = json.dumps(event, allow_nan=False).encode() + b'\n'
            if len(packet) > ipc.MAX_REPLY:
                raise ValueError('Oversized market event')
            writer.write(packet)
            async with asyncio.timeout(10):
                await writer.drain()


async def relay(
    venue: Exchange, request: m.Watch, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
) -> bytes:
    # A quiet subscription still has to stop when its CLI client disappears.
    updates = asyncio.create_task(forward(venue, request, writer))
    disconnected = asyncio.create_task(reader.read(1))
    try:
        await asyncio.wait((updates, disconnected), return_when=asyncio.FIRST_COMPLETED)
        if updates.done():
            updates.result()
        return b'.'
    finally:
        updates.cancel()
        disconnected.cancel()
        await asyncio.gather(updates, disconnected, return_exceptions=True)


class Service:
    def __init__(self, stack: AsyncExitStack):
        self.stack = stack
        self.venues: dict[tuple[type[Exchange], bool], Exchange] = {}
        self.clients = 0

    async def exchange(self, adapter: type[Exchange], profile: str | None) -> Exchange:
        key = adapter, profile is not None
        identity = None
        if profile is not None:
            identity = profiles.saved_identity(adapter.name)
            if identity is None or identity.hex() != profile:
                raise ValueError('Saved profile changed before dispatch')
        if key not in self.venues:
            opened = await self.stack.enter_async_context(adapter())
            assert opened.pool is not None
            opened.pool.views.keep_warm = profile is None
            opened.pool.foreground = profile is not None
            opened.pool.profile_id = identity
            self.venues[key] = opened
        venue = self.venues[key]
        assert venue.pool is not None
        if venue.pool.profile_id != identity:
            raise ValueError('Profile changed. Start a new session')
        return venue

    async def execute(
        self, data: bytes, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> bytes:
        try:
            call = Call.model_validate_json(data)
            adapter, request = call.resolve()
            present = await presence.confirm(reader, writer) if call.profile is not None else None
            with caller_terminal.set(present):
                venue = await self.exchange(adapter, call.profile)
                with venue.using_transport(call.mode):
                    if isinstance(request, m.Watch):
                        return await relay(venue, request, reader, writer)
                    result = await venue.execute(request)
            return result.model_dump_json().encode()
        except UnsupportedError as exc:
            error = Failure(kind='unsupported', message=str(exc), capability=exc.capability)
        except InvalidRequestError as exc:
            error = Failure(kind='invalid', message=str(exc))
        except (ValueError, RejectedError) as exc:
            error = Failure(kind='failed', message=str(exc))
        except OSError:
            error = Failure(kind='failed', message='Exchange transport failed')
        return b'!' + error.model_dump_json().encode()

    async def handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self.clients += 1
        try:
            writer.write(ipc.HELLO)
            async with asyncio.timeout(5):
                data = await reader.readline()
            if not data.endswith(b'\n') or len(data) > ipc.MAX_REQUEST:
                return
            output = await self.execute(data, reader, writer)
            if len(output) < ipc.MAX_REPLY:
                writer.write(output + b'\n')
                async with asyncio.timeout(10):
                    await writer.drain()
        except ValueError, OSError:
            return
        finally:
            writer.close()
            self.clients -= 1

    async def serve(self, listener: socket.socket, idle_seconds: float) -> None:
        loop = asyncio.get_running_loop()
        stopped = asyncio.Event()
        timer: asyncio.TimerHandle | None = None

        async def client(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
            nonlocal timer
            if stopped.is_set():
                writer.close()
                return
            if timer:
                timer.cancel()
            try:
                await self.handle(reader, writer)
            finally:
                if not self.clients:
                    timer = loop.call_later(idle_seconds, stopped.set)

        server = await asyncio.start_unix_server(
            client, sock=listener, limit=ipc.MAX_REQUEST, start_serving=False
        )
        async with server:
            timer = loop.call_later(idle_seconds, stopped.set)
            try:
                await server.start_serving()
                await stopped.wait()
            finally:
                timer.cancel()


async def serve(listener: socket.socket, idle_seconds: float = IDLE_SECONDS) -> None:
    async with AsyncExitStack() as stack:
        await Service(stack).serve(listener, idle_seconds)


if __name__ == '__main__':
    with socket.socket(fileno=int(sys.argv[1])) as inherited, suppress(KeyboardInterrupt):
        if inherited.family == socket.AF_UNIX and inherited.getsockname() == str(ipc.endpoint()):
            asyncio.run(serve(inherited))
