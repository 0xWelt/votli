"""Private per-user configuration."""

import hashlib
import json
import os
import re
import secrets
import stat
import tomllib
from contextlib import contextmanager, suppress
from pathlib import Path
from typing import TYPE_CHECKING

from votli.auth.terminal import hidden_input, interactive
from votli.core import models as m
from votli.core import transport
from votli.core.events import require_caller


if TYPE_CHECKING:
    from collections.abc import Callable, Generator

    from votli.core.exchange import Exchange


LIMIT = 16 * 1024


def validate_file(info: os.stat_result) -> None:
    if (
        not stat.S_ISREG(info.st_mode)
        or info.st_uid != os.geteuid()
        or stat.S_IMODE(info.st_mode) != 0o600
        or info.st_nlink != 1
        or info.st_size > LIMIT
    ):
        raise ValueError('凭据文件必须是本人所有、权限 0600 的独立普通文件，最大 16 KiB')


def read_bytes(root: int, name: str) -> bytes | None:
    try:
        before = os.stat(name, dir_fd=root, follow_symlinks=False)
    except FileNotFoundError:
        return None
    validate_file(before)
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_NOCTTY
    with os.fdopen(os.open(name, flags, dir_fd=root), 'rb') as stream:
        opened = os.fstat(stream.fileno())
        validate_file(opened)
        if not os.path.samestat(before, opened):
            raise ValueError('凭据文件已变动，操作中止')
        data = stream.read(LIMIT + 1)
        after = os.fstat(stream.fileno())
        validate_file(after)
        if opened.st_ctime_ns != after.st_ctime_ns or len(data) != opened.st_size:
            raise ValueError('凭据文件已变动，操作中止')
    return data


CONFIG = 'config.toml'
FIELDS = {
    'okx': ('api_key', 'secret_key', 'passphrase'),
    'binance': ('api_key', 'secret_key'),
    'bybit': ('api_key', 'secret_key'),
    'gate': ('api_key', 'secret_key'),
    'bitget': ('api_key', 'secret_key', 'passphrase'),
    'mexc': ('api_key', 'secret_key'),
    'kucoin': ('api_key', 'secret_key', 'passphrase', 'key_version'),
    'htx': ('api_key', 'secret_key'),
    'coinbase': ('api_key', 'secret_key'),
    'kraken': ('api_key', 'secret_key'),
    'uniswap': ('api_key',),
    'opinion': ('api_key',),
    'forecastex': ('ibkr_sso_bearer',),
    'limitless': ('token_id', 'secret_key'),
    'kalshi': ('api_key', 'secret_key'),
    'polymarket': ('api_key', 'secret_key', 'passphrase'),
}
type Sections = dict[str, dict[str, str]]


def check_directory(root: int) -> None:
    info = os.fstat(root)
    if info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) != 0o700:
        raise ValueError('~/.votli 必须归本人所有，权限 0700')


@contextmanager
def directory(*, create: bool = False) -> Generator[int | None]:
    home = Path.home()
    if os.name != 'posix' or not home.is_absolute():
        raise ValueError('需要 POSIX 系统和绝对用户目录')
    import fcntl

    flags = os.O_DIRECTORY | os.O_RDONLY | os.O_NOFOLLOW
    parent = os.open(home, flags)
    try:
        if create:
            with suppress(FileExistsError):
                os.mkdir('.votli', 0o700, dir_fd=parent)
        try:
            root = os.open('.votli', flags, dir_fd=parent)
        except FileNotFoundError:
            if create:
                raise
            yield None
            return
        try:
            check_directory(root)
            fcntl.flock(root, fcntl.LOCK_EX)
            yield root
        finally:
            os.close(root)
    finally:
        os.close(parent)


def decode(data: bytes | None) -> Sections:
    if data is None:
        return {}
    try:
        sections = tomllib.loads(data.decode('utf8'))
        if not sections:
            raise ValueError
        for venue, values in sections.items():
            keys = FIELDS[venue]
            if not isinstance(values, dict) or set(values) != set(keys):
                raise ValueError
            if venue == 'kucoin' and values['key_version'] not in ('2', '3'):
                raise ValueError
            for key, value in values.items():
                # A single-line PEM may contain spaces and literal backslash-n separators.
                pattern = (
                    r'[!-~][ -~]*[!-~]'
                    if venue in ('coinbase', 'kalshi') and key == 'secret_key'
                    else r'[!-~]+'
                )
                if not isinstance(value, str) or not re.fullmatch(pattern, value):
                    raise ValueError
    except KeyError, ValueError, RecursionError:
        raise ValueError('~/.votli/config.toml 格式或凭据无效，未改动') from None
    return sections


def configured() -> frozenset[str]:
    with directory() as root:
        return frozenset(decode(read_bytes(root, CONFIG))) if root is not None else frozenset()


def selected(venue: str) -> tuple[str, ...] | None:
    transport.require_account(venue)
    with directory() as root:
        values = decode(read_bytes(root, CONFIG)).get(venue) if root is not None else None
    return tuple(values[k] for k in FIELDS[venue]) if values else None


def prompt(venue: str, label: str) -> tuple[str, ...]:
    keys = tuple(f'{venue}_{key}'.upper() for key in FIELDS[venue])
    return hidden_input(label, keys)


def identity(venue: str, values: tuple[str, ...]) -> bytes:
    return hashlib.sha256(json.dumps((venue, values)).encode()).digest()


def saved_identity(venue: str) -> bytes | None:
    require_caller()
    values = selected(venue)
    return identity(venue, values) if values is not None else None


def bind_profile(pool: transport.Pool, profile: bytes | None) -> None:
    if profile is None:
        raise ValueError('A saved profile is required in a session')
    if pool.profile_id is not None and pool.profile_id != profile:
        raise ValueError('Profile changed. Start a new session')
    pool.profile_id = profile


def bind_unattended(venue: Exchange, request: m.Request) -> None:
    """Pin a saved identity after local validation, before any private operation's preflight."""
    pool = venue.pool
    assert pool is not None
    account = pool.network.account
    if account is None or pool.profile_id is not None:
        return
    if isinstance(request, m.Write):
        if not request.submit and not (isinstance(request, m.Precheck) and request.precheck):
            return
    else:
        module = next(
            group
            for group, actions in venue.operations.items()
            if type(request) in actions.values()
        )
        if venue.capabilities.public(module, type(request)):
            return
    if not interactive():
        profile = saved_identity(account)
        if profile is None:
            raise ValueError(f'Run vt --venue {account} login first')
        bind_profile(pool, profile)


def credential(venue: str, *, label: str | None = None) -> tuple[str, ...]:
    """Only explicit interactive flows can request an unsaved credential."""
    require_caller()
    values = selected(venue)
    if pool := transport.profile_pool():
        bind_profile(pool, identity(venue, values) if values is not None else None)
    if values is not None:
        return values
    if label is None or not interactive():
        raise ValueError(f'Run vt --venue {venue} login first')
    return prompt(venue, label)


def publish(root: int, sections: Sections, previous: bytes | None) -> None:
    check_directory(root)
    if not sections:
        os.unlink(CONFIG, dir_fd=root)
        return
    data = ''.join(
        f'[{venue}]\n' + ''.join(f'{key} = {json.dumps(value)}\n' for key, value in values.items())
        for venue, values in sections.items()
    ).encode()
    if len(data) > LIMIT or decode(data) != sections:
        raise ValueError('配置过大或无效')
    temp = '.config-' + secrets.token_hex(16)
    fd = os.open(temp, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600, dir_fd=root)
    try:
        with os.fdopen(fd, 'wb') as stream:
            os.fchmod(fd, 0o600)
            stream.write(data)
            stream.flush()
            os.fsync(fd)
        check_directory(root)
        if previous is None:
            os.link(temp, CONFIG, src_dir_fd=root, dst_dir_fd=root, follow_symlinks=False)
        else:
            if read_bytes(root, CONFIG) != previous:
                raise ValueError('配置已变化，未覆盖')
            os.replace(temp, CONFIG, src_dir_fd=root, dst_dir_fd=root)
    finally:
        with suppress(FileNotFoundError):
            os.unlink(temp, dir_fd=root)


def save(venue: str, prompt: Callable[[], tuple[str, ...]]) -> None:
    with directory(create=True) as root:
        if root is None:
            raise ValueError('无法创建配置目录')
        before = read_bytes(root, CONFIG)
        sections = decode(before)
    values = prompt()
    with directory(create=True) as root:
        if root is None or read_bytes(root, CONFIG) != before:
            raise ValueError('配置已变化，未覆盖')
        sections[venue] = dict(zip(FIELDS[venue], values, strict=True))
        publish(root, sections, before)


def logout(venue: str) -> bool:
    with directory() as root:
        if root is None:
            return False
        before = read_bytes(root, CONFIG)
        sections = decode(before)
        if venue not in sections:
            return False
        del sections[venue]
        publish(root, sections, before)
        return True
