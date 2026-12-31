"""Private per-user configuration. Legacy checkout files are read only on explicit migration."""

import json
import os
import re
import secrets
import stat
import tomllib
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from votli.cex.okx.client import Auth


if TYPE_CHECKING:
    from collections.abc import Callable, Generator


SOURCE = Path(__file__)
NAME = '.env'
KEYS = ('OKX_API_KEY', 'OKX_SECRET_KEY', 'OKX_PASSPHRASE')
BINANCE_NAME = '.env.binance'
BINANCE_KEYS = ('BINANCE_API_KEY', 'BINANCE_SECRET_KEY')
LIMIT = 16 * 1024


def validate_project(root: int) -> None:
    directory = os.fstat(root)
    manifest = os.stat('pyproject.toml', dir_fd=root, follow_symlinks=False)
    if not stat.S_ISREG(manifest.st_mode) or any(
        info.st_uid != os.geteuid() or info.st_mode & 0o022 for info in (directory, manifest)
    ):
        raise ValueError('项目根目录或 pyproject.toml 的所有者、类型或权限不安全')


@contextmanager
def project() -> Generator[int]:
    """Anchor all lookups to the current directory, never a parent or a supplied path."""
    try:
        if os.name != 'posix' or SOURCE.resolve(strict=True) != Path.cwd() / 'src/votli/envfile.py':
            raise ValueError('请在本项目源码根目录运行')
        root = os.open('.', os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            validate_project(root)
            yield root
        finally:
            os.close(root)
    except FileExistsError:
        raise ValueError('凭据文件已存在，未覆盖') from None
    except OSError, NotImplementedError:
        raise ValueError('无法安全访问项目凭据文件，请检查路径、权限和文件系统支持') from None


def validate_file(info: os.stat_result) -> None:
    if (
        not stat.S_ISREG(info.st_mode)
        or info.st_uid != os.geteuid()
        or stat.S_IMODE(info.st_mode) != 0o600
        or info.st_nlink != 1
        or info.st_size > LIMIT
    ):
        raise ValueError('凭据文件必须是本人所有、权限 0600 的独立普通文件，最大 16 KiB')


def _parse(data: bytes, keys: tuple[str, ...]) -> tuple[str, ...]:
    if len(data) > LIMIT or not data.isascii():
        raise ValueError('凭据文件大小或编码无效')
    values: dict[str, str] = {}
    for line in data.decode('ascii').removesuffix('\n').split('\n'):
        key, separator, value = line.partition('=')
        if not separator or key not in keys or key in values:
            raise ValueError('凭据文件字段无效或重复')
        values[key] = value
    if len(values) != len(keys):
        raise ValueError('凭据文件缺少必填字段')
    return tuple(values[key] for key in keys)


@dataclass(frozen=True, repr=False)
class BinanceAuth:
    key: str
    secret: str

    def __post_init__(self) -> None:
        if not all(re.fullmatch(r'[!-~]+', part) for part in (self.key, self.secret)):
            raise ValueError('凭据为空或含不支持的字符')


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
FIELDS = {'okx': ('api_key', 'secret_key', 'passphrase'), 'binance': ('api_key', 'secret_key')}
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
            if any(
                not isinstance(v, str) or not re.fullmatch(r'[!-~]+', v) for v in values.values()
            ):
                raise ValueError
    except KeyError, ValueError, RecursionError:
        raise ValueError('~/.votli/config.toml 格式或凭据无效，未改动') from None
    return sections


def configured() -> frozenset[str]:
    with directory() as root:
        return frozenset(decode(read_bytes(root, CONFIG))) if root is not None else frozenset()


def selected(venue: str) -> tuple[str, ...] | None:
    with directory() as root:
        values = decode(read_bytes(root, CONFIG)).get(venue) if root is not None else None
    return tuple(values[k] for k in FIELDS[venue]) if values else None


def load() -> Auth | None:
    values = selected('okx')
    return Auth(*values) if values else None


def load_binance() -> BinanceAuth | None:
    values = selected('binance')
    return BinanceAuth(*values) if values else None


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


def save(venue: str, prompt: Callable[[], tuple[str, ...]], *, replace: bool = False) -> None:
    with directory(create=True) as root:
        if root is None:
            raise ValueError('无法创建配置目录')
        before = read_bytes(root, CONFIG)
        sections = decode(before)
        if venue in sections and not replace:
            raise ValueError('所选交易所已配置，未覆盖')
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


def migrate(venue: str) -> None:
    name, keys = (NAME, KEYS) if venue == 'okx' else (BINANCE_NAME, BINANCE_KEYS)
    with project() as root:
        data = read_bytes(root, name)
        if data is None:
            raise ValueError('没有找到旧配置')
        values = _parse(data, keys)
    save(venue, lambda: values)
    if selected(venue) != values:
        raise ValueError('迁移核对失败，原文件保留')


def create(prompt: Callable[[], Auth]) -> None:
    def values() -> tuple[str, ...]:
        auth = prompt()
        return auth.key, auth.secret, auth.passphrase

    save('okx', values)


def create_binance(prompt: Callable[[], BinanceAuth]) -> None:
    def values() -> tuple[str, ...]:
        auth = prompt()
        return auth.key, auth.secret

    save('binance', values)
