"""Exit classifications and result events for exchange operations."""

from contextvars import ContextVar
from enum import IntEnum
from typing import TYPE_CHECKING


if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable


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


# A local delegate may only act while its current caller is connected.
caller_connected: ContextVar[Callable[[], bool] | None] = ContextVar(
    'caller_connected', default=None
)

# An independent CLI may hand off a single order only after receiving its live preview.
confirm_handoff: ContextVar[Callable[[], Awaitable[None]] | None] = ContextVar(
    'confirm_handoff', default=None
)

capture: ContextVar[Callable[[dict[str, object]], None]] = ContextVar('capture')


def require_caller() -> None:
    """An in-process call needs no IPC check. A delegate must still have a live client."""
    connected = caller_connected.get()
    if connected is not None and not connected():
        raise ValueError('Private client disconnected')


def emit(**fields: object) -> None:
    capture.get()(fields)
