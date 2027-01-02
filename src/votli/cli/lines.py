"""Read command lines without blocking any active subscriptions."""

import asyncio
import io
import os
import stat
import sys
from typing import TYPE_CHECKING


if TYPE_CHECKING:
    from collections.abc import AsyncGenerator


async def lines() -> AsyncGenerator[str]:
    reader = sys.stdin
    try:
        fd = reader.fileno()
    except AttributeError, io.UnsupportedOperation:
        for line in reader:
            yield line
        return

    mode = os.fstat(fd).st_mode
    if os.name == 'nt' or not (reader.isatty() or stat.S_ISFIFO(mode) or stat.S_ISSOCK(mode)):
        while line := await asyncio.to_thread(reader.readline):
            yield line
        return

    loop = asyncio.get_running_loop()
    data = bytearray()
    while True:
        ready = asyncio.Event()
        loop.add_reader(fd, ready.set)
        try:
            await ready.wait()
        finally:
            loop.remove_reader(fd)
        block = os.read(fd, 65536)
        if not block:
            if data:
                yield data.decode('utf8')
            return
        data.extend(block)
        while (end := data.find(b'\n')) >= 0:
            if end > 1024 * 1024:
                raise ValueError('Session line exceeds one MiB')
            line = data[:end].decode('utf8')
            del data[: end + 1]
            yield line
        if len(data) > 1024 * 1024:
            raise ValueError('Session line exceeds one MiB')
