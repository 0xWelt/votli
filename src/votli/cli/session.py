"""Run independent CLI requests on a single foreground exchange session."""

import asyncio
import json
import re
import shlex
import sys
from contextlib import aclosing
from typing import TYPE_CHECKING

from votli.auth.terminal import require_terminal
from votli.cli import global_options, identify_operation
from votli.cli.arguments import arguments
from votli.cli.lines import lines
from votli.cli.protocol import Response, fail
from votli.core import models as m
from votli.core.errors import InvalidRequestError, RejectedError, UnsupportedError
from votli.core.events import Exit
from votli.core.rest import unique
from votli.core.routing import SOURCES
from votli.core.transport import POOL_LIMIT


if TYPE_CHECKING:
    from collections.abc import AsyncGenerator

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
        response.submitting = request.submit
        if (
            request.submit
            or request.check
            or (isinstance(request, m.Precheck) and request.precheck)
        ):
            if not venue.capabilities.interactive(type(request)):
                fail('Only offline previews are allowed for this command')
            require_terminal()
    elif not venue.capabilities.public(argv[0], type(request)):
        if not venue.capabilities.interactive(type(request)):
            fail('Use a separate command for private snapshots')
        require_terminal()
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
        _, args = global_options(argv)
        if len(args) < 2:
            fail()
        module, verb = args[:2]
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


async def consume(source: AsyncGenerator[Row], response: Response, key: str | None) -> Row:
    count = gaps = 0
    async with aclosing(source) as stream:
        async for event in stream:
            if event.get('type') == 'gap':
                gaps += 1
            elif event.get('type') != 'snapshot':
                count += 1
            response.result.update(transport='ws', received=count, gaps=gaps)
            output_line({'id': key, 'event': event} if key is not None else event)
    response.result.update(transport='ws', received=count, gaps=gaps)
    return response.payload(Exit.OK if count and not gaps else Exit.UNKNOWN)


async def stream(venue: Exchange, module: str, request: m.Watch, mode: str) -> int:
    from votli.cli.shared import watch

    response = Response(venue=venue.name, product=venue.product, action=request.operation)
    try:
        payload = await consume(watch(venue, module, request, mode), response, None)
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


class SessionState:
    """Keep independent subscriptions and prevent reusing a submission ID."""

    def __init__(self, venue: Exchange):
        self.venue = venue
        self.submitted: set[str] = set()
        self.clients: set[str] = set()
        self.active: dict[str, asyncio.Task[None]] = {}
        self.sequence = 0

    async def submit(self, key: str | None, request: m.Write, response: Response) -> int:
        client = request.client_id if isinstance(request, m.ClientReference) else None
        if key in self.submitted or client in self.clients:
            fail('Repeated order identifier. Reconcile the original request')
        if key is not None:
            self.submitted.add(key)
        if client is not None:
            self.clients.add(client)
        try:
            result = await self.venue.execute(request, observer=response.record)
        except asyncio.CancelledError:
            payload = response.payload(Exit.INTERRUPTED)
            output_line({'id': key, 'result': payload} if key is not None else payload)
            raise
        return result.code

    async def follow(self, key: str, request: m.Watch, response: Response) -> None:
        try:
            payload = await consume(self.venue.watch(request), response, key)
        except asyncio.CancelledError:
            response.result['status'] = 'stopped'
            payload = response.payload(Exit.OK)
        except InvalidRequestError as exc:
            payload = response.payload(Exit.INVALID_ARGUMENTS, str(exc))
        except UnsupportedError as exc:
            response.capability = exc.capability
            payload = response.payload(Exit.UNSUPPORTED, str(exc))
        except ValueError, RejectedError, OSError:
            payload = response.payload(Exit.FAILED, 'Stream unavailable')
        finally:
            self.active.pop(key, None)
        output_line({'id': key, 'result': payload})

    async def run(self, key: str | None, request: m.Watch, response: Response) -> Row | None:
        if not request.follow:
            return await consume(self.venue.watch(request), response, key)
        request.bounds()
        if key is None:
            self.sequence += 1
            key = f'watch-{self.sequence}'
        if key in self.active:
            fail('Request ID is already active')
        output_line({'id': key, 'event': {'type': 'started', 'action': request.operation}})
        self.active[key] = asyncio.create_task(self.follow(key, request, response))
        # Give the iterator a chance to enter its cancellation handler.
        await asyncio.sleep(0)
        return None

    async def stop(self, key: str) -> None:
        task = self.active.get(key)
        if task is None:
            fail('Unknown subscription')
        task.cancel()
        await task

    async def aclose(self) -> None:
        tasks = tuple(self.active.values())
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


async def execute_line(
    venue: Exchange, argv: list[str], key: str | None, state: SessionState
) -> Row | None:
    if argv == ['session-status']:
        response = Response(venue=venue.name, product=venue.product, action='session_status')
        response.result = venue.session_status() | {'watchIds': sorted(state.active)}
        return response.payload(Exit.OK)
    try:
        options, args = global_options(argv)
        if options.keys() - {'--transport'}:
            fail()
    except InvalidRequestError:
        return Response(venue=venue.name, product=venue.product).payload(Exit.INVALID_ARGUMENTS)
    if mode := options.get('--transport'):
        with venue.using_transport(mode):
            return await dispatch(venue, args, key, state)
    return await dispatch(venue, args, key, state)


async def dispatch(
    venue: Exchange, argv: list[str], key: str | None, state: SessionState
) -> Row | None:
    response = Response(venue=venue.name, product=venue.product)
    try:
        if len(argv) == 2 and argv[0] == 'unwatch':
            response.action = 'unwatch'
            await state.stop(argv[1])
            return response.payload(Exit.OK)
        request = parse(venue, argv, response)
        if isinstance(request, m.Watch):
            return await state.run(key, request, response)
        if isinstance(request, m.Write) and request.submit:
            code = await state.submit(key, request, response)
        else:
            result = await venue.execute(request)
            code = result.code
            for event in result.events:
                response.record(event)
            if type(request) in SOURCES:
                response.result.setdefault('transport', 'rest')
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
    return response.payload(code)


async def session(venue: Exchange, *, jsonl: bool) -> int:
    state = SessionState(venue)
    async with venue, aclosing(state), aclosing(lines()) as source:
        assert venue.pool is not None
        venue.pool.foreground = True
        venue.pool.views.keep_warm = True
        async for raw in source:
            line = raw.strip()
            if not jsonl and line == 'exit':
                break
            if not line:
                continue
            try:
                group = commands(venue, line, jsonl=jsonl)
                if any(key in state.active for key, _ in group if key is not None):
                    fail('Request ID is already active')
            except ValueError, RecursionError:
                error = Response(venue=venue.name, product=venue.product).payload(
                    Exit.INVALID_ARGUMENTS, 'Invalid session input'
                )
                outputs = [(None, error)]
            else:
                results = await asyncio.gather(
                    *(execute_line(venue, args, key, state) for key, args in group)
                )
                outputs = [
                    (key, row)
                    for (key, _), row in zip(group, results, strict=True)
                    if row is not None
                ]
            for key, row in outputs:
                payload = {'id': key, 'result': row} if jsonl else row
                output_line(payload)
    return 0
