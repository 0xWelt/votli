"""Select one exchange before interpreting any symbols or loading credentials."""

import asyncio
import sys
from pathlib import Path
from typing import TYPE_CHECKING

from votli import CEX, VENUES, envfile
from votli import models as m
from votli.cex.base import OPERATIONS, InvalidRequestError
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


if TYPE_CHECKING:
    from types import SimpleNamespace


def select(argv: list[str], response: Response) -> tuple[CEX, list[str]]:
    name = DEFAULT_VENUE
    explicit = bool(argv) and argv[0].partition('=')[0] == '--venue'
    if explicit:
        _, sep, value = argv[0].partition('=')
        if not sep and len(argv) < 2:
            fail('--venue 需要交易所名称')
        name = value if sep else argv[1]
        argv = argv[1:] if sep else argv[2:]
    if name not in VENUES or any(v.partition('=')[0] == '--venue' for v in argv):
        fail('请在命令前只指定一次 --venue okx 或 --venue binance')
    response.venue = name
    if argv and argv[0] in ('capabilities', 'status', 'configure', 'login', 'logout', 'skill'):
        response.action = argv[0]
        if argv[0] == 'skill' or (not explicit and argv[0] != 'configure'):
            response.venue = None
    if len(argv) >= 2 and argv[0] in OPERATIONS:
        verb = argv[1].replace('-', '_')
        if verb in OPERATIONS[argv[0]] and argv[1] == verb.replace('_', '-'):
            response.action = verb
    return VENUES[name](sink=response.record), argv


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
    for index, name in enumerate(VENUES, 1):
        sys.stderr.write(f'  {index}. {name.upper() if name == "okx" else name.title()}\n')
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


def authentication(response: Response, action: str, *, migrate: bool = False) -> int:
    venue = response.venue
    if action == 'status':
        configured = envfile.configured()
        if venue is None:
            emit(
                action=action,
                venues={
                    name: 'configured' if name in configured else 'not_configured'
                    for name in VENUES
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
        elif migrate:
            envfile.migrate(venue)
            status = 'migrated'
        else:
            sys.stderr.write('将在 ~/.votli/config.toml 明文保存并更新所选交易所凭据（0600）。\n')
            keys = envfile.KEYS if venue == 'okx' else envfile.BINANCE_KEYS
            envfile.save(venue, lambda: hidden_input(venue, keys), replace=True)
            status = 'saved'
    emit(action=action, venue=venue, status=status, verified=False)
    return 0


async def invoke(venue: CEX, request: m.Request) -> int:
    async with venue:
        return (await venue.execute(request)).code


def local(venue: CEX, args: SimpleNamespace, response: Response) -> int:
    if args.action in ('login', 'logout', 'status'):
        return authentication(
            response,
            args.action,
            migrate=getattr(args, 'migrate', False),
        )
    if args.action == 'capabilities':
        capabilities(response.venue)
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
    elif args.action == 'configure':
        return venue.configure()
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
                code = local(venue, args, response)
            if args.action == 'skill_path':
                return code
    except InvalidRequestError as exc:
        raise SystemExit(response.finish(Exit.INVALID_ARGUMENTS, str(exc))) from None
    except UnsupportedError as exc:
        message = f'不支持：{exc}'
        response.result.update(
            status='not_sent' if isinstance(args, m.Write) else 'unsupported',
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
