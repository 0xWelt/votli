"""Use a real, short-lived Unix socket with all exchange I/O still intercepted."""

import asyncio
import socket
from contextlib import asynccontextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import TYPE_CHECKING

from votli.cli import ipc, service


if TYPE_CHECKING:
    from collections.abc import AsyncGenerator
    from concurrent.futures import Future

    import pytest


_connect = socket.socket.connect


@asynccontextmanager
async def local_service(
    monkeypatch: pytest.MonkeyPatch, *, idle: float = 0.25
) -> AsyncGenerator[Path]:
    loop = asyncio.get_running_loop()
    jobs: list[Future[None]] = []
    with TemporaryDirectory(dir='/tmp') as root:
        path = Path(root) / 'test.sock'

        def local(sock: socket.socket, address: str) -> None:
            assert sock.family == socket.AF_UNIX
            assert address == str(path)
            _connect(sock, address)

        def launch(listener: socket.socket) -> None:
            jobs.append(asyncio.run_coroutine_threadsafe(service.serve(listener.dup(), idle), loop))

        monkeypatch.setattr(socket.socket, 'connect', local)
        monkeypatch.delenv('VOTLI_DAEMON')
        monkeypatch.setattr(ipc, 'endpoint', lambda: path)
        monkeypatch.setattr(ipc, 'launch', launch)
        try:
            yield path
        finally:
            for job in jobs:
                await asyncio.wait_for(asyncio.wrap_future(job), 4)
            assert len(jobs) == 1
            assert not path.exists()
