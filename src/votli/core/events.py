"""Exit classifications and result events for exchange operations."""

import json
import sys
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
