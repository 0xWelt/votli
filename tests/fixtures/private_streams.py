"""Synthetic OKX user channels. No files outside the isolated test directory."""

import io
import sys
from typing import TYPE_CHECKING

from votli.auth import profiles

from tests.fixtures.streams import Script
from tests.helpers import FAKES, ID


if TYPE_CHECKING:
    import pytest


LOGIN = {'event': 'login', 'code': '0'}
ARG = {'channel': 'orders', 'instType': 'SWAP', 'instId': ID}
ACK = {'event': 'subscribe', 'id': '1', 'arg': ARG}
LIVE = {
    'instType': 'SWAP',
    'instId': ID,
    'side': 'buy',
    'posSide': 'long',
    'tdMode': 'isolated',
    'ordType': 'limit',
    'ordId': '91',
    'clOrdId': 'unit01',
    'sz': '3',
    'accFillSz': '0',
    'state': 'live',
    'uTime': '1780000000000',
}
PARTIAL = LIVE | {'accFillSz': '1', 'state': 'partially_filled', 'uTime': '1780000000010'}
FILLED = LIVE | {'accFillSz': '3', 'state': 'filled', 'uTime': '1780000000020'}


class Console(io.StringIO):
    def isatty(self) -> bool:
        return True


def install(monkeypatch: pytest.MonkeyPatch) -> Script:
    ws = Script()
    ws.install(monkeypatch)
    for stream in (sys.stdout, sys.stderr):
        monkeypatch.setattr(stream, 'isatty', lambda: True)
    monkeypatch.setattr(profiles, 'selected', lambda venue: FAKES if venue == 'okx' else None)
    return ws
