"""Terminal checks for credential management and hidden prompts."""

import getpass
import sys
import warnings


def interactive() -> bool:
    return all(
        stream is not None and stream.isatty() for stream in (sys.stdin, sys.stdout, sys.stderr)
    )


def require_terminal() -> None:
    if not interactive():
        raise ValueError('需要本机交互终端')


def hidden_input(label: str, fields: tuple[str, ...]) -> tuple[str, ...]:
    require_terminal()
    with warnings.catch_warnings():
        warnings.simplefilter('error', getpass.GetPassWarning)
        try:
            return tuple(getpass.getpass(f'{label} {name}: ') for name in fields)
        except getpass.GetPassWarning, OSError, UnicodeError:
            raise ValueError('无法隐藏输入，已取消') from None
