"""Reuse only verified, live projections of an equivalent read operation."""

import asyncio
import time
from contextlib import aclosing, contextmanager
from contextvars import Context
from copy import deepcopy
from dataclasses import dataclass
from typing import TYPE_CHECKING

from votli.core import models as m
from votli.core.errors import RejectedError, UnsupportedError
from votli.core.rest import one, rows
from votli.core.values import epoch_ms


if TYPE_CHECKING:
    from collections.abc import Generator

    from votli.core.exchange import Exchange
    from votli.core.transport import Pool
    from votli.core.values import Row


IDLE_SECONDS = 30.0
MAX_WARM = 8
type Snapshot = m.PublicWatch
SOURCES: dict[type[m.Request], type[m.PublicWatch]] = {
    m.GetFundingRate: m.WatchFundingRate,
    m.GetOpenInterest: m.WatchOpenInterest,
    m.GetMarkPrice: m.WatchMarkPrice,
    m.GetIndexPrice: m.WatchIndexPrice,
    m.GetTicker: m.WatchTicker,
    m.GetOrderBook: m.WatchOrderBook,
}


def version(pool: Pool) -> tuple[int, ...]:
    return tuple(feed.revision for feed in pool.feeds.values())


def fresh(event: Row, max_age_ms: int) -> bool:
    now = time.time_ns() // 1_000_000
    if event.get('type') == 'funding_rate':
        rate = one(rows(event.get('data')))
        timestamp = rate.get('timestamp')
        if (
            rate.get('kind') not in ('current', 'latest')
            or epoch_ms(rate.get('nextFundingTime')) <= now
        ):
            return False
    elif event.get('type') == 'ticker':
        quote = one(rows(event['data'])) if 'data' in event else event
        timestamp = quote.get('ts', quote.get('closeTime'))
    elif event.get('type') in ('mark_price', 'index_price', 'open_interest'):
        timestamp = one(rows(event.get('data'))).get('timestamp')
    elif event.get('type') == 'book':
        timestamp = event.get('timestamp')
    else:
        return False
    return -1500 <= now - epoch_ms(timestamp) <= max_age_ms


@dataclass(eq=False)
class View:
    topic: m.Watch
    max_age_ms: int | None
    value: Row | None = None
    received: float = 0.0
    state: tuple[int, ...] = ()

    def update(self, pool: Pool, data: Row) -> None:
        if self.max_age_ms is None:
            return
        self.value = None if data.get('type') == 'gap' else deepcopy(data)
        self.state = version(pool)
        self.received = time.monotonic()

    def covers(self, request: Snapshot) -> bool:
        return (
            isinstance(self.topic, m.PublicWatch)
            and type(self.topic) is type(request)
            and self.topic.symbol == request.symbol
            and (
                not isinstance(request, m.WatchOrderBook)
                or (isinstance(self.topic, m.WatchOrderBook) and self.topic.limit == request.limit)
            )
        )

    def matches(self, pool: Pool, request: Snapshot) -> bool:
        return (
            self.covers(request)
            and self.state == version(pool)
            and self.value is not None
            and self.max_age_ms is not None
            and time.monotonic() - self.received <= self.max_age_ms / 1000
            and fresh(self.value, self.max_age_ms)
        )


def project(event: Row, req: m.Request) -> Row:
    payload = deepcopy(event)
    for key in ('venue', 'product', 'type'):
        payload.pop(key, None)
    return payload | {'action': req.operation, 'transport': 'ws'}


@dataclass
class Warm:
    task: asyncio.Task[None]
    changed: asyncio.Event
    expires: asyncio.TimerHandle

    def renew(self) -> None:
        self.expires.cancel()
        self.expires = asyncio.get_running_loop().call_later(IDLE_SECONDS, self.task.cancel)


async def consume(venue: Exchange, watch: Snapshot, changed: asyncio.Event) -> None:
    # Only the live View is retained. Never write events to the calling command's sink.
    try:
        async with aclosing(venue.watch(watch)) as stream:
            async for _ in stream:
                changed.set()
    except ValueError, RejectedError, OSError:
        return


class Views:
    def __init__(self):
        self.active: set[View] = set()
        self.keep_warm = False
        self.recent: dict[Snapshot, float] = {}
        self.warm: dict[Snapshot, Warm] = {}

    async def close(self) -> None:
        self.keep_warm = False
        tasks = [entry.task for entry in self.warm.values()]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        self.recent.clear()

    def status(self, pool: Pool) -> list[Row]:
        """Use the same eligibility check as actual automatic snapshot reads."""
        result: list[Row] = []
        for view in self.active:
            topic = view.topic
            if not isinstance(topic, m.PublicWatch) or view.max_age_ms is None:
                continue
            result.append(
                {
                    'action': topic.operation,
                    'instId': topic.symbol,
                    **({'limit': topic.limit} if isinstance(topic, m.WatchOrderBook) else {}),
                    'warm': topic in self.warm,
                    'reusable': view.matches(pool, topic),
                }
            )
        return sorted(
            result, key=lambda r: (str(r['action']), str(r['instId']), str(r.get('limit')))
        )

    def reserve(self, venue: Exchange, watch: Snapshot, mode: str) -> Warm | None:
        if not self.keep_warm:
            return None
        if entry := self.warm.get(watch):
            entry.renew()
            return entry
        if len(self.warm) >= MAX_WARM or any(v.covers(watch) for v in self.active):
            return None
        loop = asyncio.get_running_loop()
        if mode == 'auto':
            now = loop.time()
            previous = self.recent.pop(watch, None)
            if previous is None or now - previous > IDLE_SECONDS:
                if len(self.recent) >= 64:
                    self.recent.pop(next(iter(self.recent)))
                self.recent[watch] = now
                return None
        changed = asyncio.Event()
        task = loop.create_task(consume(venue, watch, changed), context=Context())
        self.warm[watch] = entry = Warm(task, changed, loop.call_later(IDLE_SECONDS, task.cancel))

        def release(ended: asyncio.Task[None]) -> None:
            self.warm.pop(watch).expires.cancel()
            if not ended.cancelled():
                ended.exception()
            changed.set()

        task.add_done_callback(release)
        return entry

    def current(self, pool: Pool, watch: Snapshot) -> Row | None:
        latest = max(
            (v for v in self.active if v.matches(pool, watch)),
            key=lambda v: v.received,
            default=None,
        )
        return latest.value if latest else None

    @contextmanager
    def track(self, request: m.Watch, max_age_ms: int | None) -> Generator[list[View]]:
        views = [View(request, max_age_ms)]
        if isinstance(request, m.PublicWatch) and isinstance(request.symbol, tuple):
            views = [
                View(request.model_copy(update={'symbol': symbol}), max_age_ms)
                for symbol in request.symbols
            ]
        self.active.update(views)
        try:
            yield views
        finally:
            self.active.difference_update(views)

    async def lookup(self, venue: Exchange, pool: Pool, req: m.Request, mode: str) -> Row | None:
        if mode == 'rest':
            return None
        source = SOURCES.get(type(req))
        age = venue.capabilities.max_age_ms(source) if source else None
        if (
            isinstance(req, m.GetOrderBook)
            and (depths := venue.capabilities.stream_depths)
            and req.limit not in depths
        ):
            age = None
        if source is None or age is None:
            if mode == 'ws':
                raise UnsupportedError('No equivalent WS operation', capability='transport')
            return None
        watch: Snapshot
        if isinstance(req, m.GetOrderBook):
            watch = m.WatchOrderBook(symbol=req.symbol, limit=req.limit, follow=True)
        elif isinstance(req, m.Symbol):
            watch = source(symbol=req.symbol, follow=True)
        else:
            raise TypeError('Invalid snapshot binding')
        entry = self.reserve(venue, watch, mode)
        if current := self.current(pool, watch):
            return project(current, req)
        if mode == 'auto':
            return None
        if entry is not None:
            async with asyncio.timeout(8):
                while not entry.task.done():
                    entry.changed.clear()
                    await entry.changed.wait()
                    if current := self.current(pool, watch):
                        return project(current, req)
            raise ValueError('No synchronized WS snapshot')
        return await first_snapshot(venue, watch, req, age)


async def first_snapshot(venue: Exchange, watch: Snapshot, req: m.Request, max_age_ms: int) -> Row:
    candidate = None
    bounded = watch.model_copy(update={'follow': False, 'duration': 8})
    async with aclosing(venue.watch(bounded)) as events:
        async for event in events:
            if event.get('type') == 'gap':
                break
            if fresh(event, max_age_ms):
                candidate = event
                break
    if candidate is not None and fresh(candidate, max_age_ms):
        return project(candidate, req)
    raise ValueError('No synchronized WS snapshot')
