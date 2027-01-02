"""Reuse only verified, live projections of an equivalent read operation."""

import time
from contextlib import aclosing, contextmanager
from copy import deepcopy
from dataclasses import dataclass
from typing import TYPE_CHECKING

from votli.core import models as m
from votli.core.errors import UnsupportedError
from votli.core.rest import one, rows
from votli.core.values import epoch_ms


if TYPE_CHECKING:
    from collections.abc import Generator

    from votli.core.exchange import Exchange
    from votli.core.transport import Pool
    from votli.core.values import Row


MAX_AGE_MS = 1500
SOURCES: dict[type[m.Request], type[m.Watch]] = {
    m.GetTicker: m.WatchTicker,
    m.GetOrderBook: m.WatchOrderBook,
}


def version(pool: Pool) -> tuple[int, ...]:
    return tuple(feed.revision for feed in pool.feeds.values())


def fresh(event: Row) -> bool:
    if event.get('type') == 'ticker':
        quote = one(rows(event.get('data')))
        timestamp = quote.get('ts', quote.get('closeTime'))
    elif event.get('type') == 'book':
        timestamp = event.get('timestamp')
    else:
        return False
    return abs(time.time_ns() // 1_000_000 - epoch_ms(timestamp)) <= MAX_AGE_MS


@dataclass(eq=False)
class View:
    topic: m.Watch
    value: Row | None = None
    received: float = 0.0
    state: tuple[int, ...] = ()

    def update(self, pool: Pool, data: Row) -> None:
        if not isinstance(self.topic, (m.WatchTicker, m.WatchOrderBook)):
            return
        self.value = None if data.get('type') == 'gap' else deepcopy(data)
        self.state = version(pool)
        self.received = time.monotonic()

    def matches(self, pool: Pool, request: m.WatchTicker | m.WatchOrderBook) -> bool:
        return (
            isinstance(self.topic, (m.WatchTicker, m.WatchOrderBook))
            and type(self.topic) is type(request)
            and self.topic.symbol == request.symbol
            and (
                not isinstance(request, m.WatchOrderBook)
                or (isinstance(self.topic, m.WatchOrderBook) and self.topic.limit == request.limit)
            )
            and self.state == version(pool)
            and self.value is not None
            and time.monotonic() - self.received <= MAX_AGE_MS / 1000
            and fresh(self.value)
        )


def project(event: Row, req: m.Request) -> Row:
    payload = deepcopy(event)
    for key in ('venue', 'product', 'type'):
        payload.pop(key, None)
    return payload | {'action': req.operation, 'transport': 'ws'}


class Views:
    def __init__(self):
        self.active: set[View] = set()

    @contextmanager
    def track(self, request: m.Watch) -> Generator[View]:
        view = View(request)
        self.active.add(view)
        try:
            yield view
        finally:
            self.active.discard(view)

    async def lookup(self, venue: Exchange, pool: Pool, req: m.Request, mode: str) -> Row | None:
        if mode == 'rest':
            return None
        source = SOURCES.get(type(req))
        if source is None or not venue.capabilities.supports(source):
            if mode == 'ws':
                raise UnsupportedError('No equivalent WS operation', capability='transport')
            return None
        watch: m.WatchTicker | m.WatchOrderBook
        if isinstance(req, m.GetOrderBook):
            watch = m.WatchOrderBook(symbol=req.symbol, limit=req.limit, duration=8)
        elif isinstance(req, m.GetTicker):
            watch = m.WatchTicker(symbol=req.symbol, duration=8)
        else:
            raise TypeError('Invalid snapshot binding')
        latest = max(
            (v for v in self.active if v.matches(pool, watch)),
            key=lambda v: v.received,
            default=None,
        )
        if latest is not None and latest.value is not None:
            return project(latest.value, req)
        if mode == 'auto':
            return None
        candidate = None
        async with aclosing(venue.watch(watch)) as events:
            async for event in events:
                if event.get('type') == 'gap':
                    break
                if fresh(event):
                    candidate = event
                    break
        if candidate is not None and fresh(candidate):
            return project(candidate, req)
        raise ValueError('No synchronized WS snapshot')
