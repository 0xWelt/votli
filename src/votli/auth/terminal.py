"""Local presence and hidden terminal input for private operations."""

import getpass
import sys
import warnings

from votli.core.events import caller_terminal


def require_terminal() -> None:
    caller = caller_terminal.get()
    present = (
        caller()
        if caller is not None
        else sys.stdin.isatty() and sys.stdout.isatty() and sys.stderr.isatty()
    )
    if not present:
        raise ValueError('需要本机交互终端')


def hidden_input(label: str, fields: tuple[str, ...]) -> tuple[str, ...]:
    with warnings.catch_warnings():
        warnings.simplefilter('error', getpass.GetPassWarning)
        try:
            return tuple(getpass.getpass(f'{label} {name}: ') for name in fields)
        except getpass.GetPassWarning, OSError, UnicodeError:
            raise ValueError('无法隐藏输入，已取消') from None
