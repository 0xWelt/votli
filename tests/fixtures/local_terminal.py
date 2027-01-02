"""Only a scratch pseudo-terminal and a synthetic account are used by IPC tests."""

import os
import sys
from contextlib import contextmanager
from typing import TYPE_CHECKING
from unittest.mock import Mock

from votli.auth import profiles
from votli.cli import presence

from tests.helpers import FAKES


if TYPE_CHECKING:
    from collections.abc import Generator

    import pytest


@contextmanager
def local_terminal(monkeypatch: pytest.MonkeyPatch, *, saved: bool = False) -> Generator[int]:
    master, slave = os.openpty()
    try:
        with monkeypatch.context() as patch:
            for stream in (sys.stdin, sys.stdout, sys.stderr):
                patch.setattr(stream, 'isatty', lambda: True)
            patch.setattr(presence, 'descriptors', Mock(return_value=[slave] * 3))
            if not saved:
                patch.setattr(profiles, 'selected', lambda venue: FAKES if venue == 'okx' else None)
            yield slave
    finally:
        os.close(slave)
        os.close(master)
