"""One reader per socket. Only subscriptions may be replayed after a disconnect."""

import asyncio
from collections import defaultdict, deque
from contextlib import asynccontextmanager
from copy import deepcopy
from dataclasses import dataclass
from typing import TYPE_CHECKING, Protocol

import aiohttp

from votli.core.errors import RejectedError


if TYPE_CHECKING:
    from collections.abc import AsyncGenerator

    from votli.core.values import Row


@dataclass(frozen=True)
class Ack:
    key: str
    topic: str | None = None
    accepted: bool = True


@dataclass(frozen=True)
class Message:
    topic: str
    data: Row


@dataclass(frozen=True)
class Gap:
    reason: str


class ProtocolAdapter(Protocol):
    endpoint: str
    # Native limits on control frames per connection.
    control_limit: int
    control_window: float

    def control(self, key: str, topic: str, *, subscribe: bool) -> Row: ...
    def decode(self, raw: str) -> Ack | Message | None: ...
    async def ping(self, socket: aiohttp.ClientWebSocketResponse) -> None: ...


type Update = Message | Gap | RejectedError
type Queue = asyncio.Queue[Update]


def reset(queue: Queue, event: Gap | RejectedError) -> None:
    while not queue.empty():
        queue.get_nowait()
    queue.put_nowait(event)


class Feed:
    """A fixed endpoint in an exchange session, with bounded queues per consumer."""

    def __init__(self, session: aiohttp.ClientSession, adapter: ProtocolAdapter):
        self.session = session
        self.adapter = adapter
        self.subscribers: dict[str, set[Queue]] = defaultdict(set)
        self.changed = asyncio.Event()
        self.task: asyncio.Task[None] | None = None
        self.closed = False
        self._next_connect = 0.0

    @asynccontextmanager
    async def listen(self, topic: str) -> AsyncGenerator[Queue]:
        if self.closed or not topic:
            raise ValueError('Stream unavailable')
        queue: Queue = asyncio.Queue(maxsize=128)
        self.subscribers[topic].add(queue)
        self.changed.set()
        if self.task is None:
            self.task = asyncio.create_task(self._run())
        try:
            yield queue
        finally:
            group = self.subscribers.get(topic)
            if group and queue in group:
                group.remove(queue)
                if not group:
                    del self.subscribers[topic]
                    self.changed.set()
            if not self.subscribers:
                await self._stop()

    async def _stop(self) -> None:
        task, self.task = self.task, None
        if task is not None:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    async def close(self) -> None:
        self.closed = True
        self._invalidate(RejectedError('Session closed'))
        self.subscribers.clear()
        await self._stop()

    def _invalidate(self, error: Gap | RejectedError) -> None:
        for group in self.subscribers.values():
            for queue in group:
                reset(queue, error)

    def publish(self, event: Message) -> None:
        for queue in self.subscribers.get(event.topic, ()):
            if queue.full():
                reset(queue, Gap('overflow'))
            else:
                queue.put_nowait(deepcopy(event))

    async def _run(self) -> None:
        delay = 0.5
        clock = asyncio.get_running_loop().time
        try:
            while self.subscribers:
                await asyncio.sleep(max(0, self._next_connect - clock()))
                self._next_connect = clock() + 0.5
                start = clock()
                try:
                    async with self.session.ws_connect(
                        self.adapter.endpoint,
                        max_msg_size=4 * 1024 * 1024,
                    ) as socket:
                        await Connection(self, socket).run()
                except aiohttp.WSServerHandshakeError as exc:
                    if 400 <= exc.status < 500 and exc.status != 429:
                        raise RejectedError('WebSocket handshake refused') from None
                except aiohttp.ClientError, OSError, ValueError, TypeError:
                    pass
                self._invalidate(Gap('disconnected'))
                delay = 0.5 if clock() - start >= 30 else min(16, delay * 2)
                await asyncio.sleep(delay)
        except Exception:
            self._invalidate(RejectedError('Subscription failed'))
            self.subscribers.clear()
            self.task = None


class Connection:
    """Reset all wire acknowledgements and timers when the socket changes."""

    def __init__(self, feed: Feed, socket: aiohttp.ClientWebSocketResponse):
        self.feed = feed
        self.socket = socket
        self.active: set[str] = set()
        self.pending: dict[str, tuple[str, bool, float]] = {}
        self.timer = asyncio.Event()

    async def writer(self) -> None:
        sent: deque[float] = deque()
        clock = asyncio.get_running_loop().time
        adapter = self.feed.adapter
        sequence = 0
        self.feed.changed.set()
        while True:
            await self.feed.changed.wait()
            self.feed.changed.clear()
            waiting = {item[0] for item in self.pending.values()}
            for topic in sorted((self.active ^ self.feed.subscribers.keys()) - waiting):
                if len(sent) >= adapter.control_limit:
                    await asyncio.sleep(max(0, sent.popleft() + adapter.control_window - clock()))
                subscribe = topic in self.feed.subscribers
                if subscribe == (topic in self.active):
                    continue
                sequence += 1
                key = str(sequence)
                self.pending[key] = (topic, subscribe, clock() + 10)
                self.timer.set()
                sent.append(clock())
                await self.socket.send_json(adapter.control(key, topic, subscribe=subscribe))

    def confirm(self, event: Ack) -> None:
        if event.key not in self.pending:
            raise ValueError('Unknown subscription acknowledgement')
        topic, subscribe, _ = self.pending.pop(event.key)
        self.timer.set()
        if event.topic is not None and event.topic != topic:
            raise ValueError('Unexpected acknowledgement channel')
        if not event.accepted and subscribe:
            for queue in self.feed.subscribers.pop(topic, set()):
                reset(queue, RejectedError('Subscription rejected'))
            return
        if not event.accepted:
            raise ValueError('Unsubscribe refused')
        if subscribe:
            self.active.add(topic)
        else:
            self.active.discard(topic)
        self.feed.changed.set()

    async def reader(self) -> None:
        pong = False
        while True:
            try:
                raw = await self.socket.receive_str(timeout=10 if pong else 18)
            except TimeoutError:
                if pong:
                    raise
                await self.feed.adapter.ping(self.socket)
                pong = True
                continue
            pong = False
            event = self.feed.adapter.decode(raw)
            if isinstance(event, Ack):
                self.confirm(event)
            elif event is not None and event.topic in self.active:
                self.feed.publish(event)

    async def deadlines(self) -> None:
        while True:
            self.timer.clear()
            deadline = min((t for _, _, t in self.pending.values()), default=None)
            async with asyncio.timeout_at(deadline):
                await self.timer.wait()

    async def run(self) -> None:
        tasks = [asyncio.create_task(f()) for f in (self.writer, self.reader, self.deadlines)]
        try:
            done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            for task in done:
                task.result()
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
