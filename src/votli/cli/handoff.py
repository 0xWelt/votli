"""Per-invocation delivery of the live preview. Never cache permission to submit."""

import asyncio
import json
import re
import secrets
from typing import TYPE_CHECKING

from votli.auth import profiles
from votli.auth.terminal import require_terminal
from votli.cli import ipc
from votli.core.events import confirm_handoff
from votli.core.rest import row


if TYPE_CHECKING:
    import socket
    from typing import BinaryIO

    from votli.cli.protocol import Response
    from votli.core import models as m
    from votli.core.exchange import Exchange
    from votli.core.values import Row


async def submit(
    venue: Exchange, request: m.Write, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
) -> m.Result:
    """Allow exactly one dispatch after subscription, preflight and delivery to the client."""
    previewed = confirmed = False

    def observe(event: Row) -> None:
        nonlocal previewed
        if event.get('status') == 'preview':
            if previewed:
                raise ValueError('Unexpected second preview')
            previewed = True
        elif event.get('status') != 'not_sent':
            return
        writer.write(b'+' + json.dumps(event, allow_nan=False).encode() + b'\n')

    async def ready() -> None:
        nonlocal confirmed
        if not previewed or confirmed:
            raise ValueError('No pending handoff')
        # Only the original connection can acknowledge this particular preview.
        nonce = secrets.token_hex(16).encode() + b'\n'
        async with asyncio.timeout(3):
            writer.write(b'>' + nonce)
            await writer.drain()
            if await reader.readline() != nonce:
                raise ValueError('Order handoff interrupted')
        require_terminal()
        if venue.pool is None or profiles.saved_identity(venue.name) != venue.pool.profile_id:
            raise ValueError('Account changed during preflight')
        confirmed = True

    with confirm_handoff.set(ready):
        outcome = await venue.execute(request, observer=observe)
    # The caller already recorded the preview. Keep only the final receipt here.
    return outcome.model_copy(update={'events': (outcome.final,)})


def receive(packet: bytes, reader: BinaryIO, sock: socket.socket, response: Response) -> bytes:
    """Record the live preview before the CLI can release its own pending submission."""
    released = False
    while packet.startswith((b'+', b'>')):
        if not packet.endswith(b'\n') or len(packet) > ipc.MAX_REPLY:
            raise ValueError('Truncated handoff')
        if packet.startswith(b'+'):
            event = row(json.loads(packet[1:]))
            if event.get('status') == 'preview':
                if (
                    response.events
                    or event.get('action') != response.action
                    or event.get('wait') is not True
                ):
                    raise ValueError('Unexpected order preview')
                response.result['status'] = 'not_sent'
            elif event.get('status') != 'not_sent' or not response.events:
                raise ValueError('Invalid handoff event')
            response.record(event)
        else:
            if released or not response.events or not re.fullmatch(rb'>[0-9a-f]{32}\n', packet):
                raise ValueError('Unexpected handoff')
            require_terminal()
            # From here on, interruption is ambiguous even if sendall itself fails.
            response.result.clear()
            released = True
            sock.sendall(packet[1:])
        packet = reader.readline(ipc.MAX_REPLY + 1)
    if not released and not packet.startswith(b'!'):
        raise ValueError('Missing handoff')
    return packet
