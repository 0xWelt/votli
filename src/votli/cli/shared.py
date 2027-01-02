"""One typed CLI operation per connection. No command strings, URLs or credentials."""

import asyncio
import json
from contextlib import aclosing, suppress
from typing import TYPE_CHECKING, Literal

from votli.auth import profiles
from votli.cli import ipc, presence
from votli.core import models as m
from votli.core.errors import InvalidRequestError, UnsupportedError
from votli.core.rest import row
from votli.registry import adapter_for


if TYPE_CHECKING:
    from collections.abc import AsyncGenerator

    from votli.cli.protocol import Response
    from votli.core.exchange import Exchange
    from votli.core.values import Row


def eligible(adapter: type[Exchange], module: str, model: type[m.Request]) -> bool:
    caps = adapter.capabilities
    if not caps.supports(model):
        return False
    if issubclass(model, m.Write):
        # Only adapters implementing the pre-dispatch handoff can opt in.
        return (
            module == 'trade'
            and adapter.shared_wait
            and caps.interactive(model)
            and issubclass(model, m.WaitForOrders)
            and caps.visible(model, 'wait')
        )
    return caps.public(module, model) or caps.interactive(model)


def forwardable(request: m.Request, mode: str) -> bool:
    if isinstance(request, m.Write):
        return (
            isinstance(request, m.WaitForOrders)
            and request.submit
            and request.wait
            and not request.check
            and not (isinstance(request, m.Precheck) and request.precheck)
            and mode == 'auto'
        )
    return getattr(request, 'export_dir', None) is None


class Call(m.Model):
    venue: str
    product: str
    module: str
    action: str
    params: str
    mode: str
    profile: str | None = None

    def resolve(self) -> tuple[type[Exchange], m.Request]:
        adapter = adapter_for(self.venue, self.product)
        model = adapter.operations.get(self.module, {}).get(self.action)
        if not model or not eligible(adapter, self.module, model):
            raise ValueError('Unsupported shared operation')
        if adapter.capabilities.public(self.module, model) != (self.profile is None):
            raise ValueError('Wrong access scope')
        request = model.model_validate_json(self.params)
        if not forwardable(request, self.mode):
            raise ValueError('Operation cannot be forwarded')
        return adapter, request


class Failure(m.Model):
    kind: Literal['invalid', 'unsupported', 'failed']
    message: str
    capability: str | None = None

    def exception(self) -> ValueError:
        if self.kind == 'unsupported':
            return UnsupportedError(self.message, capability=self.capability)
        if self.kind == 'invalid':
            return InvalidRequestError(self.message)
        return ValueError(self.message)


def encode(venue: Exchange, module: str, request: m.Request, mode: str) -> bytes | None:
    if not eligible(type(venue), module, type(request)):
        return None
    if not forwardable(request, mode):
        return None
    profile = None
    if not venue.capabilities.public(module, type(request)):
        if not ipc.enabled():
            return None
        identity = profiles.saved_identity(venue.name)
        if identity is None:
            return None
        profile = identity.hex()
    call = Call(
        profile=profile,
        venue=venue.name,
        product=venue.product,
        module=module,
        action=request.operation,
        params=request.model_dump_json(exclude_unset=True, round_trip=True),
        mode=mode,
    )
    data = call.model_dump_json().encode() + b'\n'
    return data if len(data) <= ipc.MAX_REQUEST else None


def check(packet: bytes) -> None:
    if len(packet) > ipc.MAX_REPLY or not packet.endswith(b'\n'):
        raise ValueError('Incomplete local service response')
    if packet.startswith(b'!'):
        raise Failure.model_validate_json(packet[1:]).exception()


def query(
    venue: Exchange, module: str, request: m.Request, mode: str, *, response: Response | None = None
) -> m.Result | None:
    if isinstance(request, m.Write) and (response is None or not response.submitting):
        return None
    data = encode(venue, module, request, mode)
    if data is None or isinstance(request, m.Watch):
        return None
    sock = ipc.open_service()
    if sock is None:
        if isinstance(request, m.Write):
            identity = profiles.saved_identity(venue.name)
            if identity is None or identity.hex() != Call.model_validate_json(data).profile:
                raise ValueError('Account changed before direct execution')
        return None
    with sock, sock.makefile('rb') as reader:
        if isinstance(request, m.WaitForOrders) and request.wait:
            sock.settimeout(90 + (request.timeout or 30))
        sock.sendall(data)
        packet = reader.readline(ipc.MAX_REPLY + 1)
        if packet == presence.CHALLENGE and not venue.capabilities.public(module, type(request)):
            presence.prove(sock)
            packet = reader.readline(ipc.MAX_REPLY + 1)
        if isinstance(request, m.Write):
            from votli.cli import handoff

            assert response is not None
            packet = handoff.receive(packet, reader, sock, response)
    check(packet)
    result = m.Result.model_validate_json(packet)
    if (result.venue, result.action) != (venue.name, request.operation):
        raise ValueError('Unexpected local service response')
    return result


async def watch(venue: Exchange, module: str, request: m.Watch, mode: str) -> AsyncGenerator[Row]:
    data = encode(venue, module, request, mode)
    if data is None or (sock := await asyncio.to_thread(ipc.open_service)) is None:
        async with venue, aclosing(venue.watch(request)) as direct:
            async for event in direct:
                yield event
        return

    sock.setblocking(False)
    try:
        reader, writer = await asyncio.open_unix_connection(sock=sock, limit=ipc.MAX_REPLY)
    except BaseException:
        sock.close()
        raise
    try:
        writer.write(data)
        await writer.drain()
        private = not venue.capabilities.public(module, type(request))
        while True:
            packet = await reader.readline()
            if private and packet == presence.CHALLENGE:
                with writer.get_extra_info('socket').dup() as peer:
                    presence.prove(peer)
                private = False
                continue
            check(packet)
            if packet == b'.\n':
                return
            event = row(json.loads(packet))
            if (
                event.get('action') != request.operation
                or event.get('venue') != venue.name
                or event.get('product') != venue.product
            ):
                raise ValueError('Unexpected stream response')
            yield event
    finally:
        writer.close()
        with suppress(OSError):
            await writer.wait_closed()
