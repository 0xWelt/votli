"""Keep a private connection alive only for active callers and a short idle window."""

import asyncio
from contextlib import AsyncExitStack, asynccontextmanager
from contextvars import Context
from dataclasses import dataclass
from typing import TYPE_CHECKING

from votli.auth import profiles
from votli.core.routing import IDLE_SECONDS


if TYPE_CHECKING:
    from collections.abc import AsyncGenerator

    from votli.core.exchange import Exchange


@dataclass
class Account:
    venue: Exchange
    scope: AsyncExitStack
    clients: int = 0
    timer: asyncio.TimerHandle | None = None


class Accounts:
    def __init__(self):
        self.entries: dict[type[Exchange], Account] = {}
        self.closing: set[asyncio.Task[None]] = set()

    def retire(self, adapter: type[Exchange]) -> None:
        entry = self.entries.pop(adapter)
        if entry.timer:
            entry.timer.cancel()
        task = asyncio.create_task(entry.scope.aclose(), context=Context())
        self.closing.add(task)
        task.add_done_callback(self.closing.discard, context=Context())

    async def close(self) -> None:
        for adapter in list(self.entries):
            self.retire(adapter)
        await asyncio.gather(*self.closing)

    @asynccontextmanager
    async def acquire(self, adapter: type[Exchange], profile: str) -> AsyncGenerator[Exchange]:
        identity = profiles.saved_identity(adapter.name)
        if identity is None or identity.hex() != profile:
            raise ValueError('Saved profile changed before dispatch')
        if entry := self.entries.get(adapter):
            assert entry.venue.pool is not None
            if entry.venue.pool.profile_id != identity:
                if entry.clients:
                    raise ValueError('Cannot change an active account')
                self.retire(adapter)
                entry = None
        if entry is None:
            scope = AsyncExitStack()
            venue = await scope.enter_async_context(adapter())
            assert venue.pool is not None
            venue.pool.foreground = True
            venue.pool.profile_id = identity
            self.entries[adapter] = entry = Account(venue, scope)

        if entry.timer:
            entry.timer.cancel()
            entry.timer = None
        entry.clients += 1
        try:
            yield entry.venue
        finally:
            entry.clients -= 1
            if not entry.clients:
                entry.timer = asyncio.get_running_loop().call_later(
                    IDLE_SECONDS, self.retire, adapter, context=Context()
                )
