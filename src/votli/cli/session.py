"""Run independent CLI requests on a single foreground exchange session."""

import asyncio
import json
import re
import shlex
import sys
from contextlib import aclosing
from typing import TYPE_CHECKING

from votli.cli import identify_operation
from votli.cli.arguments import arguments
from votli.cli.protocol import Response, fail
from votli.core import models as m
from votli.core.errors import InvalidRequestError, RejectedError, UnsupportedError
from votli.core.events import Exit
from votli.core.rest import unique
from votli.core.transport import POOL_LIMIT


if TYPE_CHECKING:
    from votli.core.exchange import Exchange
    from votli.core.values import Row


def parse(venue: Exchange, argv: list[str], response: Response) -> m.Request:
    if (
        len(argv) < 2
        or argv[0] not in venue.operations
        or any(v.startswith('-h') or v in ('--help', '--version', '--skill-path') for v in argv)
    ):
        fail('Use a module and operation with the session selectors fixed')
    identify_operation(venue.name, venue.product, argv, response, available=True)
    if response.action is None:
        fail()
    request = arguments(venue.name, venue.product, argv)
    if not isinstance(request, m.Request):
        fail()
    if isinstance(request, m.Write):
        if (
            request.submit
            or request.check
            or (isinstance(request, m.Precheck) and request.precheck)
        ):
            fail('Only offline previews are allowed')
    elif not venue.capabilities.public(argv[0], type(request)):
        fail('Only public reads are allowed')
    return request


def tokens(packet: object) -> tuple[str, list[str]]:
    if not isinstance(packet, dict) or packet.keys() != {'id', 'argv'}:
        fail()
    key, argv = packet['id'], packet['argv']
    if not isinstance(key, str) or not re.fullmatch(r'[a-zA-Z0-9._:-]{1,64}', key):
        fail()
    if not isinstance(argv, list) or not all(isinstance(a, str) and a.isprintable() for a in argv):
        fail()
    return key, argv


type Command = tuple[str | None, list[str]]


def commands(venue: Exchange, line: str, *, jsonl: bool) -> list[Command]:
    if not jsonl:
        return [(None, shlex.split(line))]
    packet = json.loads(line, object_pairs_hook=unique)
    if not isinstance(packet, list):
        return [tokens(packet)]
    if not 1 <= len(packet) <= POOL_LIMIT:
        fail()
    group: list[Command] = []
    seen: set[str] = set()
    for entry in packet:
        key, argv = tokens(entry)
        if key in seen or len(argv) < 2:
            fail()
        seen.add(key)
        module, verb = argv[:2]
        model = venue.operations.get(module, {}).get(verb.replace('-', '_'))
        if (
            model is None
            or issubclass(model, m.Watch)
            or not venue.capabilities.public(module, model)
        ):
            fail()
        group.append((key, argv))
    return group


def output_line(data: Row) -> None:
    sys.stdout.write(json.dumps(data, allow_nan=False) + '\n')
    sys.stdout.flush()


async def consume(venue: Exchange, request: m.Watch, response: Response, key: str | None) -> Row:
    count = gaps = 0
    async with aclosing(venue.watch(request)) as stream:
        async for event in stream:
            if event.get('type') == 'gap':
                gaps += 1
            else:
                count += 1
            output_line({'id': key, 'event': event} if key is not None else event)
    response.result.update(transport='ws', received=count, gaps=gaps)
    return response.payload(Exit.OK if count and not gaps else Exit.UNKNOWN)


async def stream(venue: Exchange, request: m.Watch) -> int:
    response = Response(venue=venue.name, product=venue.product, action=request.operation)
    try:
        async with venue:
            payload = await consume(venue, request, response, None)
    except InvalidRequestError as exc:
        payload = response.payload(Exit.INVALID_ARGUMENTS, str(exc))
    except UnsupportedError as exc:
        response.capability = exc.capability
        payload = response.payload(Exit.UNSUPPORTED, str(exc))
    except ValueError, RejectedError, OSError:
        payload = response.payload(Exit.FAILED, 'Stream unavailable')
    except asyncio.CancelledError, KeyboardInterrupt:
        payload = response.payload(Exit.INTERRUPTED)
    output_line(payload)
    code = payload['exitCode']
    assert isinstance(code, int)
    return code


async def execute_line(venue: Exchange, argv: list[str], key: str | None) -> Row:
    response = Response(venue=venue.name, product=venue.product)
    try:
        request = parse(venue, argv, response)
        if isinstance(request, m.Watch):
            return await consume(venue, request, response, key)
        result = await venue.execute(request)
        for event in result.events:
            response.record(event)
    except UnsupportedError as exc:
        response.capability = exc.capability or response.action
        response.result.update(
            status='not_sent' if response.write else 'unsupported', supported=False
        )
        return response.payload(Exit.UNSUPPORTED, str(exc))
    except InvalidRequestError as exc:
        return response.payload(Exit.INVALID_ARGUMENTS, str(exc))
    except ValueError, RejectedError, OSError:
        return response.payload(Exit.FAILED, 'Operation failed')
    return response.payload(result.code)


async def session(venue: Exchange, *, jsonl: bool) -> int:
    async with venue:
        for raw in sys.stdin:
            line = raw.strip()
            if not jsonl and line == 'exit':
                break
            if not line:
                continue
            try:
                group = commands(venue, line, jsonl=jsonl)
            except ValueError, RecursionError:
                error = Response(venue=venue.name, product=venue.product).payload(
                    Exit.INVALID_ARGUMENTS, 'Invalid session input'
                )
                outputs = [(None, error)]
            else:
                results = await asyncio.gather(
                    *(execute_line(venue, args, key) for key, args in group)
                )
                outputs = [(key, row) for (key, _), row in zip(group, results, strict=True)]
            for key, row in outputs:
                payload = {'id': key, 'result': row} if jsonl else row
                output_line(payload)
    return 0
