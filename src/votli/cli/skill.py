"""Install the packaged Skill as a single user-level directory symlink."""

import os
import secrets
import stat
from contextlib import ExitStack
from pathlib import Path


NAME = 'votli'
ENTRY = 'SKILL.md'


def flags() -> int:
    return os.O_DIRECTORY | os.O_RDONLY | os.O_NOFOLLOW


def directory(root: int, name: str, stack: ExitStack) -> int:
    fd = os.open(name, flags(), dir_fd=root)
    stack.callback(os.close, fd)
    info = os.fstat(fd)
    if info.st_uid != os.geteuid() or info.st_mode & 0o022:
        raise ValueError('用户技能目录属主或写权限不安全')
    return fd


def mode(root: int, name: str) -> int:
    try:
        return os.stat(name, dir_fd=root, follow_symlinks=False).st_mode
    except FileNotFoundError:
        return 0


def legacy(root: int, source: Path | None) -> bool:
    """Upgrade the previous real directory without traversing the old file link."""
    with ExitStack() as stack:
        old = directory(root, NAME, stack)
        entry = mode(old, ENTRY)
        if source is None:
            if not stat.S_ISLNK(entry):
                return False
            os.unlink(ENTRY, dir_fd=old)
            return True
        if set(os.listdir(old)) - {ENTRY} or (entry and not stat.S_ISLNK(entry)):
            raise ValueError('已有目录包含其他文件，请先移走 ~/.agents/skills/votli 再安装')

        # A directory cannot be replaced directly with a link. Keep it intact until
        # the new link exists, and never recursively delete a user directory.
        backup = f'.votli-{secrets.token_hex(12)}'
        os.rename(NAME, backup, src_dir_fd=root, dst_dir_fd=root)
        try:
            os.symlink(source, NAME, dir_fd=root)
        except OSError:
            os.rename(backup, NAME, src_dir_fd=root, dst_dir_fd=root)
            raise
        if entry:
            os.unlink(ENTRY, dir_fd=old)
        os.rmdir(backup, dir_fd=root)
        return True


def update(root: int, source: Path | None) -> bool:
    current = mode(root, NAME)
    if stat.S_ISDIR(current):
        return legacy(root, source)
    if source is None:
        if not stat.S_ISLNK(current):
            return False
        os.unlink(NAME, dir_fd=root)
        return True
    if not current:
        os.symlink(source, NAME, dir_fd=root)
        return True
    if not stat.S_ISLNK(current):
        raise ValueError('安装路径已被普通文件占用')
    if os.readlink(NAME, dir_fd=root) == str(source):
        return False
    temp = f'.votli-{secrets.token_hex(12)}'
    os.symlink(source, temp, dir_fd=root)
    try:
        os.replace(temp, NAME, src_dir_fd=root, dst_dir_fd=root)
    except OSError:
        os.unlink(temp, dir_fd=root)
        raise
    return True


def manage(source: Path | None) -> tuple[Path, bool]:
    home = Path.home()
    if os.name != 'posix' or not home.is_absolute():
        raise ValueError('需要 POSIX 系统和绝对用户目录')
    destination = home / '.agents' / 'skills' / NAME
    try:
        if source is not None:
            source = source.resolve(strict=True)
            slot = destination.parent.resolve() / NAME
            if source.is_relative_to(slot) or slot.is_relative_to(source):
                raise ValueError('技能源目录与安装目录重叠')
            if not (source / ENTRY).is_file():
                raise ValueError('未找到 Votli Skill，请检查安装')
        with ExitStack() as stack:
            root = os.open(home, flags())
            stack.callback(os.close, root)
            for name in ('.agents', 'skills'):
                if source is not None:
                    try:
                        os.mkdir(name, 0o700, dir_fd=root)
                    except FileExistsError:
                        pass
                root = directory(root, name, stack)
            return destination, update(root, source)
    except FileNotFoundError:
        if source is None:
            return destination, False
        raise ValueError('无法定位技能文件或目录') from None
    except OSError:
        raise ValueError('无法管理 ~/.agents/skills/votli，请检查权限与目录链接') from None
