"""One typed CLI operation per connection. No command strings, URLs or credentials."""

import asyncio
import json
from contextlib import aclosing, suppress
from typing import TYPE_CHECKING, Literal

from votli.cli import ipc
from votli.core import models as m
from votli.core.errors import InvalidRequestError, UnsupportedError
from votli.core.rest import row
from votli.registry import adapter_for


if TYPE_CHECKING:
    from collections.abc import AsyncGenerator

    from votli.core.exchange import Exchange
    from votli.core.values import Row


def eligible(adapter: type[Exchange], module: str, model: type[m.Request]) -> bool:
    caps = adapter.capabilities
    return (
        module == 'market'
        and not issubclass(model, m.Write)
        and caps.supports(model)
        and caps.public(module, model)
    )


class Call(m.Model):
    venue: str
    product: str
    module: str
    action: str
    params: str
    mode: str

    def resolve(self) -> tuple[type[Exchange], m.Request]:
        adapter = adapter_for(self.venue, self.product)
        model = adapter.operations.get(self.module, {}).get(self.action)
        if not model or not eligible(adapter, self.module, model):
            raise ValueError('Not a shared market request')
        return adapter, model.model_validate_json(self.params)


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
    call = Call(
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


def query(venue: Exchange, module: str, request: m.Request, mode: str) -> m.Result | None:
    data = encode(venue, module, request, mode)
    if data is None or isinstance(request, m.Watch):
        return None
    sock = ipc.open_service()
    if sock is None:
        return None
    with sock, sock.makefile('rb') as reader:
        sock.sendall(data)
        packet = reader.readline(ipc.MAX_REPLY + 1)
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
        while True:
            packet = await reader.readline()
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
