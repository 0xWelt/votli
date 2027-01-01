"""Test-only exchange replies and intercepted, single-use requests."""

import json
from collections import deque
from typing import TYPE_CHECKING
from urllib.parse import parse_qs, urlsplit

from votli.auth import profiles
from votli.core import transport


if TYPE_CHECKING:
    import pytest

    from votli.core.values import Row


class Wire:
    def __init__(
        self, monkeypatch: pytest.MonkeyPatch, venue: str, host: str, *extra_hosts: str
    ) -> None:
        self.calls: list[tuple[str, str, dict[str, str], bytes]] = []
        self.queue: deque[object] = deque()
        self.host = host
        self.extra_hosts = extra_hosts
        self.venue = venue
        monkeypatch.setattr(transport, 'send', self.send)

    def login(self) -> None:
        values = ('fake-key', 'fake-secret', 'fake-pass', '2')[: len(profiles.FIELDS[self.venue])]
        profiles.save(self.venue, lambda: values)

    def reply(self, *values: object) -> None:
        self.queue.extend(values)

    async def send(
        self, method: str, url: str, headers: dict[str, str], body: bytes = b''
    ) -> transport.Response:
        assert url.startswith(tuple('https://' + h + '/' for h in (self.host, *self.extra_hosts)))
        assert self.queue, 'Unexpected exchange request'
        self.calls.append((method, url, headers, body))
        data = self.queue.popleft()
        if isinstance(data, BaseException):
            raise data
        if isinstance(data, transport.Response):
            return data
        return transport.Response(200, json.dumps(data).encode())

    def params(self, index: int = -1) -> dict[str, list[str]]:
        return parse_qs(urlsplit(self.calls[index][1]).query)

    def body(self, index: int = -1) -> Row:
        return json.loads(self.calls[index][3])
