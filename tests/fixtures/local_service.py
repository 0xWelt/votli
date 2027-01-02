"""Use a real, short-lived Unix socket with all exchange I/O still intercepted."""

import asyncio
import socket
import sys
from contextlib import asynccontextmanager, contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import TYPE_CHECKING

from votli.auth import profiles
from votli.cli import ipc, service

from tests.helpers import FAKES


if TYPE_CHECKING:
    from collections.abc import AsyncGenerator, Generator
    from concurrent.futures import Future

    import pytest


@contextmanager
def private_client(monkeypatch: pytest.MonkeyPatch, *, saved: bool = False) -> Generator[None]:
    """Exercise the real local protocol with redirected streams and synthetic credentials."""
    with monkeypatch.context() as patch:
        for stream in (sys.stdin, sys.stdout, sys.stderr):
            patch.setattr(stream, 'isatty', lambda: False)
        if not saved:
            patch.setattr(profiles, 'selected', lambda venue: FAKES if venue == 'okx' else None)
        yield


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
