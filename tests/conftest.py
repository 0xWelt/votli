import getpass
import socket
import sys
from typing import TYPE_CHECKING
from unittest.mock import AsyncMock, Mock

import pytest

from votli.core import transport
from votli.exchanges.okx import adapter as okx_venue

from tests.fixtures.binance import Exchange
from tests.helpers import CLIENT_ID, FAKES, reply


if TYPE_CHECKING:
    from pathlib import Path


@pytest.fixture(autouse=True)
def checkout(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    # Never let the tests open the developer's project credentials.
    monkeypatch.setenv('HOME', str(tmp_path.resolve()))
    # Never forward a test's mocked exchange calls to an unmocked process.
    monkeypatch.setenv('VOTLI_DAEMON', '0')
    root = tmp_path.resolve() / 'checkout'
    root.mkdir(mode=0o700)
    monkeypatch.chdir(root)
    return root


@pytest.fixture(autouse=True)
def wire(monkeypatch: pytest.MonkeyPatch) -> Mock:
    # Even a missing HTTP mock must not reach any external service.
    def offline(*_args: object, **_kwargs: object) -> None:
        pytest.fail('network disabled in tests')

    monkeypatch.setattr(socket, 'getaddrinfo', offline)
    monkeypatch.setattr(socket.socket, 'connect', offline)
    harness = Mock()

    async def intercept(
        method: str, url: str, headers: dict[str, str], body: bytes = b''
    ) -> transport.Response:
        assert url.startswith('https://openapi.okx.com/')
        conn = harness.connect('openapi.okx.com', timeout=10)
        try:
            conn.request(
                method, url.removeprefix('https://openapi.okx.com'), body=body, headers=headers
            )
            response = conn.getresponse()
            return transport.Response(response.status, response.read())
        finally:
            conn.close()

    monkeypatch.setattr(transport, 'send', intercept)
    monkeypatch.setattr('votli.exchanges.okx.history.sleep', AsyncMock())
    monkeypatch.setattr('votli.exchanges.binance.history.sleep', AsyncMock())
    monkeypatch.setattr(okx_venue, 'uuid4', lambda: Mock(hex=CLIENT_ID))
    monkeypatch.setattr('builtins.input', harness.confirm)
    monkeypatch.setattr(getpass, 'getpass', harness.credentials)
    monkeypatch.setattr(sys.stdin, 'isatty', lambda: True)
    harness.confirm.side_effect = AssertionError('Unexpected interactive confirmation')
    harness.credentials.side_effect = FAKES
    harness.http = harness.connect.return_value
    harness.config = reply({'posMode': 'long_short_mode'})
    return harness


@pytest.fixture
def exchange(monkeypatch: pytest.MonkeyPatch) -> Exchange:
    mock = Exchange()
    mock.install(monkeypatch)
    return mock
