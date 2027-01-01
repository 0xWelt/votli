"""Select one exchange before interpreting any symbols or loading credentials."""

import asyncio
import sys
from pathlib import Path
from typing import TYPE_CHECKING

from votli import ALL_VENUES, PRODUCTS, REGISTRY, Exchange, envfile
from votli import models as m
from votli.cex.runtime import (
    Exit,
    RejectedError,
    UnsupportedError,
    capture,
    emit,
    hidden_input,
    require_terminal,
)
from votli.cli.arguments import arguments, fail
from votli.cli.capabilities import DEFAULT_VENUE, capabilities
from votli.cli.protocol import Response
from votli.cli.skill import manage
from votli.exchange import InvalidRequestError


if TYPE_CHECKING:
    from types import SimpleNamespace


LOGIN_VENUES = tuple(name for name in ALL_VENUES if name in envfile.FIELDS)


def global_options(argv: list[str]) -> tuple[dict[str, str], list[str]]:
    options: dict[str, str] = {}
    while argv and argv[0].partition('=')[0] in ('--venue', '--product'):
        flag, sep, value = argv[0].partition('=')
        if flag in options or (not sep and len(argv) < 2):
            fail('Specify the venue and product once before the command')
        options[flag] = value if sep else argv[1]
        argv = argv[1:] if sep else argv[2:]
    if any(v.partition('=')[0] in ('--venue', '--product') for v in argv):
        fail('Place venue and product before the command')
    if '--product' in options and argv and argv[0] in ('login', 'logout', 'status', 'skill'):
        fail('Credentials and skills are not product-specific')
    if (
        options.get('--product', 'usdt_perpetual') not in PRODUCTS
        or options.get('--venue', DEFAULT_VENUE) not in ALL_VENUES
    ):
        fail('Invalid venue or product')
    return options, argv


def select(argv: list[str], response: Response) -> tuple[Exchange, list[str]]:
    options, argv = global_options(argv)
    name = options.get('--venue', DEFAULT_VENUE)
    product = options.get('--product', 'usdt_perpetual')
    explicit = '--venue' in options
    response.product = product
    response.venue = name
    if argv and argv[0] in ('capabilities', 'status', 'login', 'logout', 'skill'):
        response.action = argv[0]
        if argv[0] == 'skill' or not explicit:
            response.venue = None
    if len(argv) >= 2 and REGISTRY.action(argv[0], argv[1]):
        response.action = argv[1].replace('-', '_')
    adapter = PRODUCTS[product].get(name)
    if adapter is None:
        local_action = response.action in ('login', 'logout', 'status', 'skill') or argv in (
            ['--version'],
            ['--skill-path'],
            ['-h'],
            ['--help'],
        )
        metadata = local_action or response.action == 'capabilities'
        if metadata and '--product' not in options:
            # Only local commands may use another registry for their parser.
            product = next(key for key, venues in PRODUCTS.items() if name in venues)
            adapter = PRODUCTS[product][name]
            if response.action == 'capabilities':
                response.product = product
        elif metadata and not explicit:
            adapter = next(iter(PRODUCTS[product].values()))
        else:
            raise UnsupportedError('Unavailable product for this venue', capability='product')
    return adapter(sink=response.record), argv


def skill_path() -> Path:
    package = Path(__file__).resolve().parents[1]
    # Editable installs must follow the checked-out skill, never the caller's cwd.
    base = package.parent.parent / '.agents' if package.parent.name == 'src' else package
    directory = base / 'skills' / 'votli'
    if not (directory / 'SKILL.md').is_file():
        raise ValueError('未找到 Votli Skill，请检查安装')
    return directory


def choose_venue(action: str) -> str:
    sys.stderr.write(f'选择交易所 ({action})\n')
    choices = {}
    for index, name in enumerate(LOGIN_VENUES, 1):
        label = {'okx': 'OKX', 'kucoin': 'KuCoin', 'mexc': 'MEXC', 'htx': 'HTX'}.get(
            name, name.title()
        )
        sys.stderr.write(f'  {index}. {label}\n')
        choices[str(index)] = name
        choices[name] = name
    sys.stderr.write('输入编号或名称，回车取消 > ')
    sys.stderr.flush()
    choice = input().strip().lower()
    if not choice:
        raise ValueError('已取消，未更改配置')
    if choice not in choices:
        fail('无效的交易所选择，未更改配置')
    return choices[choice]


def authentication(response: Response, action: str) -> int:
    venue = response.venue
    if venue is not None and venue not in LOGIN_VENUES:
        raise UnsupportedError('No local credential profile', capability='credentials')
    if action == 'status':
        configured = envfile.configured()
        if venue is None:
            emit(
                action=action,
                venues={
                    name: 'configured' if name in configured else 'not_configured'
                    for name in LOGIN_VENUES
                },
                verified=False,
            )
            return 0
        status = 'configured' if venue in configured else 'not_configured'
    else:
        require_terminal()
        if venue is None:
            venue = choose_venue(action)
            response.venue = venue
        if action == 'logout':
            status = 'removed' if envfile.logout(venue) else 'not_configured'
        else:
            sys.stderr.write('将在 ~/.votli/config.toml 明文保存并更新所选交易所凭据（0600）。\n')
            if venue == 'coinbase':
                sys.stderr.write('使用 CDP 的 ECDSA 密钥，将 PEM 换行写作字面量 \\n。\n')
            keys = tuple(f'{venue}_{key}'.upper() for key in envfile.FIELDS[venue])
            envfile.save(venue, lambda: hidden_input(venue, keys))
            status = 'saved'
    emit(action=action, venue=venue, status=status, verified=False)
    return 0


async def invoke(venue: Exchange, request: m.Request) -> int:
    async with venue:
        return (await venue.execute(request)).code


def local(args: SimpleNamespace, response: Response) -> int:
    if args.action in ('login', 'logout', 'status'):
        return authentication(response, args.action)
    if args.action == 'capabilities':
        capabilities(response.venue, response.product)
    elif args.action == 'skill_path':
        sys.stdout.write(str(skill_path()) + '\n')
    elif args.action == 'skill':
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


def main() -> int:
    response = Response()
    try:
        venue, argv = select(sys.argv[1:], response)
        args = arguments(venue, argv)
        if isinstance(args, m.Request):
            response.action = args.operation
            response.submitting = isinstance(args, m.Write) and args.submit
            code = asyncio.run(invoke(venue, args))
        else:
            response.action = f'skill.{args.operation}' if args.action == 'skill' else args.action
            if args.action == 'skill_path':
                response.venue = None
            with capture.set(response.record):
                code = local(args, response)
            if args.action == 'skill_path':
                return code
    except InvalidRequestError as exc:
        raise SystemExit(response.finish(Exit.INVALID_ARGUMENTS, str(exc))) from None
    except UnsupportedError as exc:
        action = REGISTRY.actions.get(response.action or '')
        write = action is not None and action.write
        response.capability = exc.capability or response.action
        message = f'不支持：{exc}'
        response.result.update(
            status='not_sent' if write else 'unsupported',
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
    return response.finish(code)
