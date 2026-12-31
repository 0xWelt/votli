"""The CLI contract shared by venue adapters. No credentials or network at import."""

import getpass
import json
import re
import sys
import warnings
from contextvars import ContextVar
from enum import IntEnum
from typing import TYPE_CHECKING


if TYPE_CHECKING:
    from collections.abc import Callable


class Exit(IntEnum):
    OK = 0
    FAILED = 1
    INVALID_ARGUMENTS = 2
    UNSUPPORTED = 3
    REJECTED = 4
    PARTIAL = 5
    UNKNOWN = 6
    INTERRUPTED = 130


def receipt_exit(status: object) -> Exit:
    if status == 'accepted':
        return Exit.OK
    if status == 'rejected':
        return Exit.REJECTED
    if status == 'partial':
        return Exit.PARTIAL
    return Exit.UNKNOWN


class RejectedError(Exception):
    """Explicit API rejection, without echoing arbitrary server text."""


class UnsupportedError(ValueError):
    """A valid intent cannot be expressed by one native exchange operation."""

    def __init__(self, message: str, *, capability: str | None = None):
        super().__init__(message)
        self.capability = capability


def order_id(value: str) -> str:
    if not re.fullmatch('[1-9][0-9]{0,31}', value):
        raise ValueError('无效的 ordId')
    return value


def client_id(value: str) -> str:
    if not re.fullmatch('[a-zA-Z0-9]{1,32}', value):
        raise ValueError('无效的 clOrdId')
    return value


capture: ContextVar[Callable[[dict[str, object]], None] | None] = ContextVar(
    'capture', default=None
)


def emit(**fields: object) -> None:
    if sink := capture.get():
        sink(fields)
        return
    output(fields)


def output(fields: dict[str, object]) -> None:
    sys.stdout.write(json.dumps(fields, ensure_ascii=False, allow_nan=False, indent=2) + '\n')
    sys.stdout.flush()


def require_terminal() -> None:
    if not (sys.stdin.isatty() and sys.stdout.isatty() and sys.stderr.isatty()):
        raise ValueError('需要本机交互终端')


def hidden_input(label: str, fields: tuple[str, ...]) -> tuple[str, ...]:
    with warnings.catch_warnings():
        warnings.simplefilter('error', getpass.GetPassWarning)
        try:
            return tuple(getpass.getpass(f'{label} {name}: ') for name in fields)
        except getpass.GetPassWarning, OSError, UnicodeError:
            raise ValueError('无法隐藏输入，已取消') from None
