"""Idle-expiring local exchange pools for standalone CLI reads."""

import asyncio
import socket
import sys
from contextlib import AsyncExitStack, suppress
from typing import TYPE_CHECKING

from votli.cli import ipc
from votli.cli.shared import Call, Failure
from votli.core.errors import InvalidRequestError, RejectedError, UnsupportedError
from votli.core.routing import IDLE_SECONDS


if TYPE_CHECKING:
    from votli.core.exchange import Exchange


class Service:
    def __init__(self, stack: AsyncExitStack):
        self.stack = stack
        self.venues: dict[type[Exchange], Exchange] = {}
        self.clients = 0

    async def execute(self, data: bytes) -> bytes:
        try:
            call = Call.model_validate_json(data)
            adapter, request = call.resolve()
            if adapter not in self.venues:
                opened = await self.stack.enter_async_context(adapter())
                assert opened.pool is not None
                opened.pool.views.keep_warm = True
                self.venues[adapter] = opened
            venue = self.venues[adapter]
            with venue.using_transport(call.mode):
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
            output = await self.execute(data)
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
