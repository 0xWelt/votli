"""A scripted socket. Handshakes and subscriptions never reach a network."""

import asyncio
import json
from contextlib import asynccontextmanager
from typing import TYPE_CHECKING, Any

import aiohttp

from votli.core.streams import Ack, Message


if TYPE_CHECKING:
    from collections.abc import AsyncGenerator

    import pytest

    from votli.core.values import Row


class Script:
    def __init__(self):
        self.inbox: asyncio.Queue[str | Exception] = asyncio.Queue()
        self.sent: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        self.opened: list[str] = []
        self.headers: list[object] = []
        self.closed = 0

    def install(
        self, monkeypatch: pytest.MonkeyPatch, *, endpoints: dict[str, Script] | None = None
    ) -> None:
        @asynccontextmanager
        async def connect(
            _session: aiohttp.ClientSession, url: str, **_kw: object
        ) -> AsyncGenerator[Script]:
            socket = endpoints[url] if endpoints is not None else self
            socket.opened.append(url)
            socket.headers.append(_kw.get('headers'))
            try:
                yield socket
            finally:
                socket.closed += 1

        monkeypatch.setattr(aiohttp.ClientSession, 'ws_connect', connect)

    async def request(self) -> dict[str, Any]:
        return await asyncio.wait_for(self.sent.get(), 3)

    async def send_json(self, data: dict[str, Any]) -> None:
        self.sent.put_nowait(data)

    async def send_str(self, text: str) -> None:
        self.sent.put_nowait({'text': text})

    def push(self, *frames: object) -> None:
        for item in frames:
            self.inbox.put_nowait(item if isinstance(item, (str, Exception)) else json.dumps(item))

    async def receive_str(self, **options: float) -> str:
        message = await asyncio.wait_for(self.inbox.get(), options['timeout'])
        if isinstance(message, Exception):
            raise message
        return message


class Demo:
    endpoint = 'wss://example.org/quotes'
    control_limit = 4
    control_window = 0.1

    def control(self, key: str, topic: str, *, subscribe: bool) -> Row:
        return {'key': key, 'topic': topic, 'subscribe': subscribe}

    def decode(self, raw: str) -> Ack | Message | None:
        if raw == 'pong':
            return None
        frame = json.loads(raw)
        if 'key' in frame:
            return Ack(frame['key'], frame['topic'], frame.get('accepted', True))
        return Message(frame['topic'], frame)

    async def ping(self, socket: aiohttp.ClientWebSocketResponse) -> None:
        await socket.send_str('ping')
