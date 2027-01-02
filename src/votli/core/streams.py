"""One reader per socket. Only subscriptions may be replayed after a disconnect."""

import asyncio
import time
from collections import defaultdict, deque
from contextlib import asynccontextmanager
from contextvars import Context
from copy import deepcopy
from dataclasses import dataclass
from typing import TYPE_CHECKING, Protocol, runtime_checkable

import aiohttp

from votli.core.errors import RejectedError
from votli.core.events import caller_connected


if TYPE_CHECKING:
    from collections.abc import AsyncGenerator, Callable

    from votli.core.values import Row


IDLE_SECONDS = 30.0


@dataclass(frozen=True)
class Ack:
    key: str | None
    topic: str | None = None
    accepted: bool = True
    subscribed: bool | None = None
    topics: tuple[str, ...] | None = None


@dataclass(frozen=True)
class Message:
    topic: str
    data: Row
    buffer_until_ready: bool = False


class Transient(Message):
    """An event sharing a channel with snapshots. Never retain or replay it."""


class Initial(Message):
    """A native public snapshot that confirms its own subscription."""


class Ready(Message):
    """A confirmed subscription boundary for consumers that take a REST snapshot."""


class Login(Protocol):
    async def __call__(self, socket: aiohttp.ClientWebSocketResponse, /) -> None: ...


@dataclass(frozen=True)
class Gap:
    reason: str

    def for_symbols(self, symbols: tuple[str, ...]) -> Row:
        scope = {'instId': symbols[0]} if len(symbols) == 1 else {'instIds': list(symbols)}
        return {'type': 'gap', 'reason': self.reason, **scope}


class ProtocolAdapter(Protocol):
    endpoint: str
    # Native limits on control frames per connection.
    control_limit: int
    control_window: float

    def control(self, key: str, topic: str, *, subscribe: bool) -> Row: ...
    def decode(self, raw: str) -> Ack | Message | tuple[Message, ...] | None: ...
    async def ping(self, socket: aiohttp.ClientWebSocketResponse) -> None: ...


@runtime_checkable
class PeriodicPing(Protocol):
    ping_interval: float

    def pong(self, raw: str, /) -> bool: ...


@runtime_checkable
class BatchAdapter(Protocol):
    def control_many(self, key: str, topics: tuple[str, ...], *, subscribe: bool) -> Row: ...


type Update = Message | Gap | RejectedError
type Fold = Callable[[Row | None, Row], Row | None]


class Queue(asyncio.Queue[Update]):
    """A snapshot fetch must not bridge a disconnect or a consumer overrun."""

    generation: int = 0
    notify: bool = False

    def __init__(self, maxsize: int = 0, topics: tuple[str, ...] = ()):
        super().__init__(maxsize)
        self.caller = caller_connected.get()
        self.topics = topics
        self.pending = set(topics) if len(topics) > 1 else set()
        self.buffer: list[Message] = []

    def deliver(self, event: Message) -> None:
        # Some exchanges acknowledge each member separately. No partial group is ready.
        if self.pending:
            self.buffer.append(event)
        else:
            self.put_nowait(event)

    def ready(self, topic: str) -> None:
        self.pending.discard(topic)
        if not self.pending:
            for event in self.buffer:
                self.put_nowait(event)
            self.buffer.clear()
        if self.notify:
            self.put_nowait(Ready(topic, {}))


def reset(queue: Queue, event: Gap | RejectedError) -> None:
    queue.generation += 1
    queue.buffer.clear()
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

    def _has_caller(self) -> bool:
        # Resolve presence from current subscribers, never from the client that opened the socket.
        return any(
            q.caller is not None and q.caller()
            for group in self.subscribers.values()
            for q in group
        )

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
        self,
        topic: str | tuple[str, ...],
        *,
        fold: Fold | None = None,
        notify: bool = False,
        keep_open: bool = False,
    ) -> AsyncGenerator[Queue]:
        await self._resume()
        topics = (topic,) if isinstance(topic, str) else topic
        if self.closed or not topics or not all(topics) or len(set(topics)) != len(topics):
            raise ValueError('Stream unavailable')
        if len(topics) > 1 and (
            notify or self.login is not None or not isinstance(self.adapter, BatchAdapter)
        ):
            raise ValueError('No native group subscription')
        if any(t in self.subscribers and self.folds.get(t) is not fold for t in topics):
            raise ValueError('Conflicting channel decoder')
        queue = Queue(maxsize=128, topics=topics)
        queue.notify = notify
        for name in topics:
            if fold is not None:
                self.folds[name] = fold
            if name in self.confirmed:
                queue.ready(name)
            if name in self.latest:
                queue.deliver(Message(name, deepcopy(self.latest[name])))
            self.subscribers[name].add(queue)
        self.changed.set()
        if self.task is None:
            # An idle authenticated reader must not retain the submitting command's
            # event sink, receipts, or context-local dispatch guard.
            context = Context() if self.login else None
            if context is not None and queue.caller is not None:
                context.run(caller_connected.set, self._has_caller)
            self.task = asyncio.create_task(self._run(), context=context)
        try:
            yield queue
        finally:
            for name in topics:
                await self._leave(name, queue, keep_open=keep_open or queue.caller is not None)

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
        for queue in {q for group in self.subscribers.values() for q in group}:
            if len(queue.topics) > 1:
                queue.pending = set(queue.topics)
            reset(queue, error)

    def publish(self, event: Message) -> bool:
        if not isinstance(event, Transient) and (fold := self.folds.get(event.topic)):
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
            if queue.qsize() + len(queue.buffer) >= queue.maxsize:
                self.revision += 1
                reset(queue, Gap('overflow'))
                queue.ready(event.topic)
            else:
                queue.deliver(deepcopy(event))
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
                        headers=getattr(self.adapter, 'headers', None),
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


@dataclass
class Pending:
    topics: set[str]
    subscribe: bool
    deadline: float


class Connection:
    """Reset all wire acknowledgements and timers when the socket changes."""

    def __init__(self, feed: Feed, socket: aiohttp.ClientWebSocketResponse):
        self.feed = feed
        self.socket = socket
        self.active: set[str] = set()
        self.resync: set[str] = set()
        self.pending: dict[str, Pending] = {}
        self.groups: dict[str, tuple[str, ...]] = {}
        self.early: dict[str, list[Message]] = {}
        self.timer = asyncio.Event()
        self.pong = asyncio.Event()

    def batch(self, topic: str, remaining: set[str], *, subscribe: bool) -> tuple[str, ...]:
        if subscribe:
            candidates = max((q.topics for q in self.feed.subscribers[topic]), key=len)
            selected = tuple(
                t
                for t in candidates
                if t in remaining and t not in self.resync and t not in self.active
            )
            for name in selected:
                self.groups[name] = selected
            return selected
        return tuple(
            name
            for name in self.groups.get(topic, (topic,))
            if name in remaining
            and name in self.active
            and (name not in self.feed.subscribers or name in self.resync)
        )

    async def writer(self) -> None:
        sent: deque[float] = deque()
        clock = asyncio.get_running_loop().time
        adapter = self.feed.adapter
        sequence = 0
        self.feed.changed.set()
        while True:
            await self.feed.changed.wait()
            self.feed.changed.clear()
            waiting = {name for item in self.pending.values() for name in item.topics}
            wanted = self.feed.subscribers.keys() - self.resync
            remaining = (self.active ^ wanted) - waiting
            for topic in sorted(remaining):
                if topic not in remaining:
                    continue
                if len(sent) >= adapter.control_limit:
                    await asyncio.sleep(max(0, sent.popleft() + adapter.control_window - clock()))
                if sent and (spacing := getattr(adapter, 'control_spacing', 0)):
                    await asyncio.sleep(max(0, sent[-1] + spacing - clock()))
                subscribe = topic in self.feed.subscribers and topic not in self.resync
                if subscribe == (topic in self.active):
                    continue
                sequence += 1
                key = str(sequence)
                topics = self.batch(topic, remaining, subscribe=subscribe)
                remaining.difference_update(topics)
                self.pending[key] = Pending(set(topics), subscribe, clock() + 10)
                if not subscribe:
                    self.feed.confirmed.difference_update(topics)
                self.timer.set()
                sent.append(clock())
                if len(topics) > 1:
                    assert isinstance(adapter, BatchAdapter)
                    frame = adapter.control_many(key, topics, subscribe=subscribe)
                else:
                    frame = adapter.control(key, topic, subscribe=subscribe)
                await self.socket.send_json(frame)
                if (
                    not subscribe
                    and self.feed.login is None
                    and getattr(adapter, 'silent_unsubscribe', False)
                ):
                    # This protocol never acknowledges unsubscribe. A later subscription
                    # still has to receive its own initial snapshot.
                    del self.pending[key]
                    for name in topics:
                        self.retire(name)
                    self.timer.set()
                    self.feed.changed.set()

    def confirm(self, event: Ack) -> None:
        key = event.key
        if key is None:
            # Certain protocols echo only the native channel and operation.
            matches = [
                k
                for k, p in self.pending.items()
                if event.topic in p.topics and event.subscribed == p.subscribe
            ]
            if len(matches) != 1:
                raise RejectedError('Ambiguous subscription confirmation')
            key = matches[0]
        if key not in self.pending:
            raise ValueError('Unknown subscription acknowledgement')
        pending = self.pending[key]
        if event.topics is not None and (
            len(event.topics) != len(pending.topics) or set(event.topics) != pending.topics
        ):
            raise RejectedError('Unexpected subscription group')
        if event.topic is not None and event.topic not in pending.topics:
            raise ValueError('Unexpected acknowledgement channel')
        if event.subscribed is not None and event.subscribed != pending.subscribe:
            raise ValueError('Unexpected acknowledgement operation')
        targets = {event.topic} if event.topic is not None else pending.topics.copy()
        for topic in targets:
            self.confirm_one(event, topic, subscribe=pending.subscribe)
            initial = self.early.pop(topic, [])
            if pending.subscribe and event.accepted:
                for item in initial:
                    self.publish(item)
        pending.topics.difference_update(targets)
        if not pending.topics:
            del self.pending[key]
        self.timer.set()
        self.feed.changed.set()

    def confirm_one(self, event: Ack, topic: str, *, subscribe: bool) -> None:
        if not event.accepted and subscribe:
            self.groups.pop(topic, None)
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
            self.retire(topic)

    def retire(self, topic: str) -> None:
        self.groups.pop(topic, None)
        self.active.discard(topic)
        self.resync.discard(topic)

    def publish(self, event: Message) -> None:
        topic = event.topic
        if topic in self.resync:
            return
        if (
            isinstance(event, Initial)
            and self.feed.login is None
            and any(p.subscribe and topic in p.topics for p in self.pending.values())
        ):
            self.confirm(Ack(None, topic, subscribed=True))
        if topic in self.active and topic in self.feed.confirmed:
            if not self.feed.publish(event):
                self.resync.add(topic)
                self.feed.changed.set()
        elif (
            event.buffer_until_ready
            and self.feed.login is None
            and any(p.subscribe and topic in p.topics for p in self.pending.values())
        ):
            if sum(map(len, self.early.values())) >= 128:
                raise ValueError('Too much data before subscription confirmation')
            self.early.setdefault(topic, []).append(event)

    async def heartbeat(self, interval: float) -> None:
        while True:
            await asyncio.sleep(interval)
            self.pong.clear()
            await self.feed.adapter.ping(self.socket)
            await asyncio.wait_for(self.pong.wait(), 10)

    async def reader(self) -> None:
        pong = False
        adapter = self.feed.adapter
        periodic = adapter if isinstance(adapter, PeriodicPing) else None
        while True:
            try:
                timeout = periodic.ping_interval + 12 if periodic else 10 if pong else 18
                raw = await self.socket.receive_str(timeout=timeout)
            except TimeoutError:
                if pong or periodic:
                    raise
                await self.feed.adapter.ping(self.socket)
                pong = True
                continue
            pong = False
            if periodic and periodic.pong(raw):
                self.pong.set()
                continue
            event = self.feed.adapter.decode(raw)
            if isinstance(event, Ack):
                self.confirm(event)
            elif isinstance(event, tuple):
                for message in event:
                    self.publish(message)
            elif event is not None:
                self.publish(event)

    async def deadlines(self) -> None:
        while True:
            self.timer.clear()
            deadline = min((p.deadline for p in self.pending.values()), default=None)
            async with asyncio.timeout_at(deadline):
                await self.timer.wait()

    async def run(self) -> None:
        tasks = [asyncio.create_task(f()) for f in (self.writer, self.reader, self.deadlines)]
        if isinstance(self.feed.adapter, PeriodicPing):
            tasks.append(asyncio.create_task(self.heartbeat(self.feed.adapter.ping_interval)))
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
