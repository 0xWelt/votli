"""Select one exchange before interpreting any symbols or loading credentials."""

import asyncio
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING

from votli import ALL_VENUES, __version__
from votli.cli.protocol import DEFAULT_VENUE, LOCAL_ACTIONS, Response, fail
from votli.core.errors import InvalidRequestError, RejectedError, UnsupportedError
from votli.core.events import Exit, capture, emit
from votli.registry import PRODUCT_NAMES, adapter_for, catalog, routes, venues_for


if TYPE_CHECKING:
    from votli.core import models as m
    from votli.core.exchange import Exchange


def global_options(argv: list[str]) -> tuple[dict[str, str], list[str]]:
    options: dict[str, str] = {}
    selectors = ('--venue', '--product', '--transport')
    while argv and argv[0].partition('=')[0] in selectors:
        flag, sep, value = argv[0].partition('=')
        if flag in options or (not sep and len(argv) < 2):
            fail('Specify the venue and product once before the command')
        options[flag] = value if sep else argv[1]
        argv = argv[1:] if sep else argv[2:]
    if options.get('--transport', 'auto') not in ('auto', 'rest', 'ws'):
        fail('Choose --transport auto, rest or ws')
    if any(v.partition('=')[0] in selectors for v in argv):
        fail('Place venue and product before the command')
    if '--product' in options and argv and argv[0] in ('login', 'logout', 'status', 'skill'):
        fail('Credentials and skills are not product-specific')
    if (
        options.get('--product', 'usdt_perpetual') not in PRODUCT_NAMES
        or options.get('--venue', DEFAULT_VENUE) not in ALL_VENUES
    ):
        fail('Invalid venue or product')
    return options, argv


def identify_operation(
    name: str, product: str, argv: list[str], response: Response, *, available: bool
) -> None:
    if len(argv) < 2 or argv[0] not in ('market', 'account', 'trade'):
        return
    module, verb = argv[:2]
    if '_' in verb or verb.startswith('-'):
        return
    operation = verb.replace('-', '_')
    if available:
        adapter = adapter_for(name, product)
        model = adapter.operations.get(module, {}).get(operation)
        if model is not None:
            from votli.core.models import Write

            response.action = operation
            response.write = issubclass(model, Write)
            if argv[2:] not in (['-h'], ['--help']):
                adapter.capabilities.require(model)
            return

    # Only a missing binding needs the union to distinguish unsupported from misspelled.
    if action := catalog().action(module, verb):
        response.action = operation
        response.write = action.write
        if available:
            raise UnsupportedError('Unavailable for the selected product', capability=operation)


def select(argv: list[str], response: Response) -> tuple[str, str, list[str]]:
    options, argv = global_options(argv)
    response.transport = options.get('--transport')
    name = options.get('--venue', DEFAULT_VENUE)
    product = options.get('--product', 'usdt_perpetual')
    explicit = '--venue' in options
    response.product = product
    response.venue = name
    if argv and argv[0] in LOCAL_ACTIONS:
        response.action = argv[0]
        if argv[0] == 'skill' or not explicit:
            response.venue = None

    choices = routes(name)
    available = product in choices
    identify_operation(name, product, argv, response, available=available)
    if not available:
        metadata = response.action in LOCAL_ACTIONS or argv in (
            ['--version'],
            ['--skill-path'],
            ['-h'],
            ['--help'],
        )
        if metadata and '--product' not in options:
            product = choices[0]
            if response.action == 'capabilities':
                response.product = product
        elif metadata and not explicit:
            name = venues_for(product)[0]
        else:
            raise UnsupportedError('Unavailable product for this venue', capability='product')
    return name, product, argv


def skill_path() -> Path:
    package = Path(__file__).resolve().parents[1]
    # Editable installs must follow the checked-out skill, never the caller's cwd.
    base = package.parent.parent / '.agents' if package.parent.name == 'src' else package
    directory = base / 'skills' / 'votli'
    if not (directory / 'SKILL.md').is_file():
        raise ValueError('未找到 Votli Skill，请检查安装')
    return directory


async def invoke(venue: Exchange, request: m.Request) -> int:
    async with venue:
        return (await venue.execute(request)).code


def local(args: SimpleNamespace, response: Response) -> int:
    if args.action in ('login', 'logout', 'status'):
        from votli.cli.credentials import authentication

        return authentication(response, args.action)
    if args.action == 'capabilities':
        from votli.cli.capabilities import capabilities

        capabilities(response.venue, response.product, module=args.module, operation=args.operation)
    elif args.action == 'skill':
        from votli.cli.skill import manage

        installing = args.operation == 'install'
        destination, changed = manage(skill_path() if installing else None)
        status = 'installed' if installing else 'uninstalled'
        emit(
            action=f'skill.{args.operation}',
            status=status if changed else 'unchanged',
            path=str(destination),
        )
    else:
        fail()
    return 0


def dispatch(response: Response) -> int:
    name, product, argv = select(sys.argv[1:], response)
    if argv == ['--version']:
        sys.stdout.write(f'Votli {__version__}\n')
        raise SystemExit(0)
    if argv == ['--skill-path']:
        response.venue = None
        response.action = 'skill_path'
        sys.stdout.write(str(skill_path()) + '\n')
        return 0

    from votli.cli.arguments import arguments
    from votli.core import models as m
    from votli.core.routing import SOURCES

    args = arguments(name, product, argv)
    if isinstance(args, SimpleNamespace) and args.action == 'session':
        from votli.cli.session import session

        venue = adapter_for(name, product)()
        with venue.using_transport(response.transport or 'auto'):
            try:
                return asyncio.run(session(venue, jsonl=args.jsonl))
            except asyncio.CancelledError, KeyboardInterrupt:
                # A submission already emitted its correlated receipt. Avoid
                # appending a separate, unframed invocation result to JSON Lines.
                return Exit.INTERRUPTED
    if isinstance(args, m.Request):
        venue = adapter_for(name, product)(sink=response.record)
        with venue.using_transport(response.transport or 'auto'):
            if isinstance(args, m.Watch):
                from votli.cli.session import stream

                return asyncio.run(stream(venue, argv[0], args, response.transport or 'auto'))
            response.action = args.operation
            response.write = isinstance(args, m.Write)
            response.submitting = isinstance(args, m.Write) and args.submit
            from votli.cli.shared import query

            shared = query(venue, argv[0], args, response.transport or 'auto', response=response)
            if shared is None:
                code = asyncio.run(invoke(venue, args))
            else:
                for event in shared.events:
                    response.record(event)
                code = shared.code
            if response.transport and type(args) in SOURCES:
                response.result.setdefault('transport', 'rest')
    else:
        response.action = f'skill.{args.operation}' if args.action == 'skill' else args.action
        with capture.set(response.record):
            code = local(args, response)
    return response.finish(code)


def main() -> int:
    response = Response()
    try:
        return dispatch(response)
    except InvalidRequestError as exc:
        raise SystemExit(response.finish(Exit.INVALID_ARGUMENTS, str(exc))) from None
    except UnsupportedError as exc:
        response.capability = exc.capability or response.action
        message = f'不支持：{exc}'
        response.result.update(
            status='not_sent' if response.write else 'unsupported',
            supported=False,
            warning=message,
        )
        return response.finish(Exit.UNSUPPORTED, message)
    except KeyboardInterrupt, asyncio.CancelledError, EOFError:
        return response.finish(Exit.INTERRUPTED)
    except OSError, UnicodeError:
        return response.finish(Exit.FAILED, '无法完成操作，请核对终端记录。')
    except (ValueError, RejectedError) as exc:
        return response.finish(Exit.FAILED, str(exc))
