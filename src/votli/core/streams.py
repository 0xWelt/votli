"""One reader per socket. Only subscriptions may be replayed after a disconnect."""

import asyncio
import time
from collections import defaultdict, deque
from contextlib import asynccontextmanager
from contextvars import Context
from copy import deepcopy
from dataclasses import dataclass
from typing import TYPE_CHECKING, Protocol

import aiohttp

from votli.core.errors import RejectedError


if TYPE_CHECKING:
    from collections.abc import AsyncGenerator, Callable

    from votli.core.values import Row


IDLE_SECONDS = 30.0


@dataclass(frozen=True)
class Ack:
    key: str
    topic: str | None = None
    accepted: bool = True
    subscribed: bool | None = None


@dataclass(frozen=True)
class Message:
    topic: str
    data: Row


class Ready(Message):
    """A confirmed subscription boundary for consumers that take a REST snapshot."""


class Login(Protocol):
    async def __call__(self, socket: aiohttp.ClientWebSocketResponse, /) -> None: ...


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
type Fold = Callable[[Row | None, Row], Row | None]


class Queue(asyncio.Queue[Update]):
    """A snapshot fetch must not bridge a disconnect or a consumer overrun."""

    generation: int = 0
    notify: bool = False

    def ready(self, topic: str) -> None:
        if self.notify:
            self.put_nowait(Ready(topic, {}))


def reset(queue: Queue, event: Gap | RejectedError) -> None:
    queue.generation += 1
    while not queue.empty():
        queue.get_nowait()
    queue.put_nowait(event)


class Feed:
    """A fixed endpoint in an exchange session, with bounded queues per consumer."""

    def __init__(
        self, session: aiohttp.ClientSession, adapter: ProtocolAdapter, login: Login | None = None
    ):
        self.session = session
        self.adapter = adapter
        self.login = login
        self.confirmed: set[str] = set()
        self.subscribers: dict[str, set[Queue]] = defaultdict(set)
        self.folds: dict[str, Fold] = {}
        self.latest: dict[str, Row] = {}
        self.changed = asyncio.Event()
        self.task: asyncio.Task[None] | None = None
        self.closed = False
        self._next_connect = 0.0
        self._idle: asyncio.TimerHandle | None = None
        self.revision = 0
        self.connected = False
        self.reconnecting = False
        self.reconnects = 0
        self.received: dict[str, float] = {}

    def status(self) -> Row:
        """Report local activity without serializing endpoints, logins or message data."""
        now = time.monotonic()
        if self.connected:
            state = 'connected' if self.subscribers else 'idle'
        elif self.task is not None and not self.task.done():
            state = 'reconnecting' if self.reconnecting else 'connecting'
        else:
            state = 'closed'
        return {
            'state': state,
            'private': self.login is not None,
            'reconnects': self.reconnects,
            'subscriptions': [
                {
                    'topic': topic if self.login is None else topic.partition(':')[0],
                    'listeners': len(group),
                    'confirmed': topic in self.confirmed,
                    'lastUpdateAgeMs': int((now - self.received[topic]) * 1000)
                    if topic in self.received and topic in self.confirmed
                    else None,
                }
                for topic, group in sorted(self.subscribers.items())
            ],
        }

    async def _resume(self) -> None:
        if self._idle is not None:
            self._idle.cancel()
            self._idle = None
        task = self.task
        if task is not None and (task.cancelling() or task.done()):
            await asyncio.gather(task, return_exceptions=True)
            if self.task is task:
                self.task = None

    @asynccontextmanager
    async def listen(
        self, topic: str, *, fold: Fold | None = None, notify: bool = False, keep_open: bool = False
    ) -> AsyncGenerator[Queue]:
        await self._resume()
        if self.closed or not topic:
            raise ValueError('Stream unavailable')
        if topic in self.subscribers and self.folds.get(topic) is not fold:
            raise ValueError('Conflicting channel decoder')
        if fold is not None:
            self.folds[topic] = fold
        queue = Queue(maxsize=128)
        queue.notify = notify
        if topic in self.confirmed:
            queue.ready(topic)
        if topic in self.latest:
            queue.put_nowait(Message(topic, deepcopy(self.latest[topic])))
        self.subscribers[topic].add(queue)
        self.changed.set()
        if self.task is None:
            # An idle authenticated reader must not retain the submitting command's
            # event sink, receipts, or context-local dispatch guard.
            self.task = asyncio.create_task(self._run(), context=Context() if self.login else None)
        try:
            yield queue
        finally:
            await self._leave(topic, queue, keep_open=keep_open)

    async def _leave(self, topic: str, queue: Queue, *, keep_open: bool) -> None:
        group = self.subscribers.get(topic)
        if group and queue in group:
            group.remove(queue)
            if not group:
                del self.subscribers[topic]
        if topic not in self.subscribers:
            self.received.pop(topic, None)
            self.latest.pop(topic, None)
            self.folds.pop(topic, None)
            self.changed.set()
        if not self.subscribers:
            if keep_open and self.login and self.task and topic in self.confirmed:
                self._idle = asyncio.get_running_loop().call_later(
                    IDLE_SECONDS, self.task.cancel, context=Context()
                )
            else:
                await self._stop()

    async def _stop(self) -> None:
        if self._idle is not None:
            self._idle.cancel()
            self._idle = None
        self.confirmed.clear()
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
        self.revision += 1
        self.confirmed.clear()
        self.latest.clear()
        self.received.clear()
        for group in self.subscribers.values():
            for queue in group:
                reset(queue, error)

    def publish(self, event: Message) -> bool:
        if fold := self.folds.get(event.topic):
            try:
                view = fold(self.latest.get(event.topic), event.data)
            except ValueError:
                self.received.pop(event.topic, None)
                self.confirmed.discard(event.topic)
                self.latest.pop(event.topic, None)
                self.revision += 1
                for queue in self.subscribers.get(event.topic, ()):
                    reset(queue, Gap('resync'))
                return False
            if view is None:
                return True
            self.latest[event.topic] = view
            event = Message(event.topic, view)
        self.received[event.topic] = time.monotonic()
        for queue in self.subscribers.get(event.topic, ()):
            if queue.full():
                self.revision += 1
                reset(queue, Gap('overflow'))
                queue.ready(event.topic)
            else:
                queue.put_nowait(deepcopy(event))
        return True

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
                        if self.login is not None:
                            await self.login(socket)
                        if self.reconnecting:
                            self.reconnects += 1
                        self.reconnecting = False
                        self.connected = True
                        try:
                            await Connection(self, socket).run()
                        finally:
                            self.connected = False
                except aiohttp.WSServerHandshakeError as exc:
                    if 400 <= exc.status < 500 and exc.status != 429:
                        raise RejectedError('WebSocket handshake refused') from None
                except aiohttp.ClientError, OSError, ValueError, TypeError:
                    pass
                self._invalidate(Gap('disconnected'))
                if not self.subscribers:
                    return
                self.reconnecting = True
                delay = 0.5 if clock() - start >= 30 else min(16, delay * 2)
                await asyncio.sleep(delay)
        except Exception:
            self._invalidate(RejectedError('Subscription failed'))
            self.subscribers.clear()
            self.task = None
        finally:
            self.reconnecting = False
            self.received.clear()


class Connection:
    """Reset all wire acknowledgements and timers when the socket changes."""

    def __init__(self, feed: Feed, socket: aiohttp.ClientWebSocketResponse):
        self.feed = feed
        self.socket = socket
        self.active: set[str] = set()
        self.resync: set[str] = set()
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
            wanted = self.feed.subscribers.keys() - self.resync
            for topic in sorted((self.active ^ wanted) - waiting):
                if len(sent) >= adapter.control_limit:
                    await asyncio.sleep(max(0, sent.popleft() + adapter.control_window - clock()))
                subscribe = topic in self.feed.subscribers and topic not in self.resync
                if subscribe == (topic in self.active):
                    continue
                sequence += 1
                key = str(sequence)
                self.pending[key] = (topic, subscribe, clock() + 10)
                if not subscribe:
                    self.feed.confirmed.discard(topic)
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
        if event.subscribed is not None and event.subscribed != subscribe:
            raise ValueError('Unexpected acknowledgement operation')
        if not event.accepted and subscribe:
            for queue in self.feed.subscribers.pop(topic, set()):
                reset(queue, RejectedError('Subscription rejected'))
            return
        if not event.accepted:
            raise ValueError('Unsubscribe refused')
        if subscribe:
            self.active.add(topic)
            self.feed.confirmed.add(topic)
            for queue in self.feed.subscribers.get(topic, ()):
                queue.ready(topic)
        else:
            self.active.discard(topic)
            self.resync.discard(topic)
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
            elif (
                event is not None
                and event.topic in self.active
                and event.topic in self.feed.confirmed
                and event.topic not in self.resync
                and not self.feed.publish(event)
            ):
                self.resync.add(event.topic)
                self.feed.changed.set()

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
            self.feed.revision += 1
            self.feed.confirmed.clear()
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
