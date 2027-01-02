"""Confirm local presence for one IPC request. Never use a caller's terminal for I/O."""

import asyncio
import os
import socket
import sys
from typing import TYPE_CHECKING

from votli.auth.terminal import require_terminal


if TYPE_CHECKING:
    from collections.abc import Callable


CHALLENGE = b'?\n'


def descriptors() -> list[int]:
    require_terminal()
    return [stream.fileno() for stream in (sys.stdin, sys.stdout, sys.stderr)]


def prove(sock: socket.socket) -> None:
    if socket.send_fds(sock, [b'T'], descriptors()) != 1:
        raise ValueError('Terminal proof unavailable')


def verify(sock: socket.socket) -> None:
    with sock:
        sock.settimeout(3)
        marker, fds, flags, _ = socket.recv_fds(sock, 1, 3)
        try:
            if (
                marker != b'T'
                or flags & socket.MSG_CTRUNC
                or len(fds) != 3
                or not all(map(os.isatty, fds))
            ):
                raise ValueError('Expected three terminal descriptors')
        finally:
            for fd in fds:
                os.close(fd)


async def confirm(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> Callable[[], bool]:
    # Pause the normal reader before asking for ancillary data. recv_fds must
    # consume the next byte itself. The peer can neither assert nor cache presence.
    channel = writer.transport
    if not isinstance(channel, asyncio.ReadTransport):
        raise OSError('Missing Unix transport')
    channel.pause_reading()
    try:
        writer.write(CHALLENGE)
        await writer.drain()
        await asyncio.to_thread(verify, writer.get_extra_info('socket').dup())
    finally:
        channel.resume_reading()
    return lambda: not reader.at_eof() and not writer.is_closing()
