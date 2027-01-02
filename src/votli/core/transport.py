"""One pool per exchange session. Never replay a signed request."""

import asyncio
from contextvars import ContextVar, Token
from dataclasses import dataclass
from typing import TYPE_CHECKING, Protocol

import aiohttp
from yarl import URL

from votli.core.streams import Feed, Login, ProtocolAdapter


if TYPE_CHECKING:
    from collections.abc import Callable


POOL_LIMIT = 8


class ScopedStream(Protocol):
    """Some authenticated endpoints allow only one filter per socket."""

    endpoint: str

    def bind(self, login: Login, topic: str, /) -> ProtocolAdapter: ...


@dataclass(frozen=True, repr=False)
class Response:
    status: int
    content: bytes


@dataclass(frozen=True)
class Network:
    hosts: frozenset[str]
    account: str | None = None
    min_interval: float = 0.05
    path_intervals: tuple[tuple[str, float], ...] = ()
    streams: tuple[ProtocolAdapter, ...] = ()
    private_streams: tuple[ProtocolAdapter, ...] = ()
    scoped_streams: tuple[ScopedStream, ...] = ()


async def reject_redirect(
    _session: aiohttp.ClientSession, _context: object, _params: aiohttp.TraceRequestRedirectParams
) -> None:
    raise ValueError('Exchange redirects are disabled')


class Pool:
    def __init__(self, network: Network):
        from votli.core.routing import Views

        self.views = Views()
        self.network = network
        self.feeds: dict[tuple[str, bool] | tuple[str, bool, str], Feed] = {}
        self._login: Login | None = None
        self.foreground = False
        self.profile_id: bytes | None = None
        trace = aiohttp.TraceConfig()
        trace.on_request_redirect.append(reject_redirect)
        self.session = aiohttp.ClientSession(
            trace_configs=[trace],
            connector=aiohttp.TCPConnector(limit=POOL_LIMIT, limit_per_host=POOL_LIMIT),
            trust_env=False,
            cookie_jar=aiohttp.DummyCookieJar(),
            timeout=aiohttp.ClientTimeout(total=10, connect=5),
        )
        self.gate = asyncio.Lock()
        self.next_start = 0.0
        self.intervals = dict(network.path_intervals)
        self.path_gates = {path: asyncio.Lock() for path in self.intervals}
        self.ready: dict[str, float] = {}

    def feed(self, adapter: ProtocolAdapter, *, login: Login | None = None) -> Feed:
        allowed = self.network.streams if login is None else self.network.private_streams
        if not any(item is adapter for item in allowed):
            raise ValueError('Invalid stream origin')
        self._verify_stream(adapter.endpoint, login)
        # A venue can serve public and authenticated channels at the same URL.
        key = (adapter.endpoint, login is not None)
        if key not in self.feeds:
            self.feeds[key] = Feed(self.session, adapter, login)
        feed = self.feeds[key]
        if feed.adapter is not adapter or feed.login != login:
            raise ValueError('Conflicting stream scope')
        return feed

    def scoped_feed(self, factory: ScopedStream, login: Login, topic: str) -> Feed:
        if not topic or not any(item is factory for item in self.network.scoped_streams):
            raise ValueError('Invalid stream origin')
        self._verify_stream(factory.endpoint, login)
        if self._login is None or self._login != login:
            raise ValueError('Missing stream identity')
        key = (factory.endpoint, True, topic)
        if key not in self.feeds:
            for k, feed in list(self.feeds.items()):
                if len(k) == 3 and feed.task is None and not feed.subscribers:
                    del self.feeds[k]
            # Leave room for the initial REST snapshot and public streams.
            if sum(len(k) == 3 for k in self.feeds) >= POOL_LIMIT - len(self.network.streams) - 1:
                raise ValueError('Private stream pool is full')
            adapter = factory.bind(login, topic)
            if adapter.endpoint != factory.endpoint:
                raise ValueError('Conflicting stream origin')
            self.feeds[key] = Feed(self.session, adapter, login)
        return self.feeds[key]

    def _verify_stream(self, address: str, login: Login | None) -> None:
        endpoint = URL(address)
        if (
            endpoint.scheme != 'wss'
            or not endpoint.host
            or endpoint.port != 443
            or endpoint.raw_user is not None
            or endpoint.raw_password is not None
            or endpoint.raw_fragment
            or endpoint.raw_query_string
            or self.session.closed
        ):
            raise ValueError('Invalid stream origin')
        if login is not None:
            if not self.network.account or (self._login is not None and self._login != login):
                raise ValueError('Private session identity changed')
            self._login = login

    async def close(self) -> None:
        try:
            await self.views.close()
            for feed in self.feeds.values():
                await feed.close()
            self.feeds.clear()
            self._login = None
        finally:
            self.profile_id = None
            await self.session.close()

    async def _start(self) -> None:
        async with self.gate:
            loop = asyncio.get_running_loop()
            await asyncio.sleep(max(0.0, self.next_start - loop.time()))
            self.next_start = loop.time() + self.network.min_interval

    async def pace(self, path: str) -> None:
        # Waiting for a slow portfolio endpoint must not stall another route.
        if path not in self.intervals:
            await self._start()
            return
        async with self.path_gates[path]:
            loop = asyncio.get_running_loop()
            if path in self.ready:
                await asyncio.sleep(max(0.0, self.ready[path] - loop.time()))
            await self._start()
            self.ready[path] = loop.time() + self.intervals[path]


_pool: ContextVar[Pool] = ContextVar('pool')
before_write: ContextVar[Callable[[], None] | None] = ContextVar('before_write', default=None)


def profile_pool() -> Pool | None:
    pool = _pool.get(None)
    return pool if pool and (pool.foreground or pool.profile_id is not None) else None


def account_pool(venue: str) -> Pool:
    require_account(venue)
    return _pool.get()


def bind(pool: Pool) -> Token[Pool]:
    return _pool.set(pool)


def require_account(venue: str) -> None:
    # Configuration management runs outside an exchange session.
    pool = _pool.get(None)
    if pool and (pool.network.account != venue or pool.session.closed):
        raise ValueError('Invalid account scope')


async def send(method: str, url: str, headers: dict[str, str], body: bytes = b'') -> Response:
    pool = _pool.get()
    target = URL(url, encoded=True)
    if (
        target.scheme != 'https'
        or target.host not in pool.network.hosts
        or target.port != 443
        or target.raw_user is not None
        or target.raw_password is not None
        or target.raw_fragment
        or any(key.lower() == 'host' for key in headers)
    ):
        raise ValueError('Invalid venue origin')
    used = False

    async def once(
        req: aiohttp.ClientRequest, handler: aiohttp.ClientHandlerType
    ) -> aiohttp.ClientResponse:
        nonlocal used
        # aiohttp can retry even PUT/DELETE on a failed persistent connection.
        if used:
            raise ValueError('Automatic replay blocked')
        used = True
        return await handler(req)

    await pool.pace(target.raw_path)
    if method == 'POST' and (guard := before_write.get()):
        guard()
    try:
        async with pool.session.request(
            method,
            target,
            headers=headers,
            data=body or None,
            allow_redirects=False,
            middlewares=(once,),
        ) as response:
            data = bytearray()
            async for chunk in response.content.iter_chunked(65536):
                data.extend(chunk)
                if len(data) > 32 * 1024 * 1024:
                    raise ValueError('Oversized response')
            return Response(response.status, bytes(data))
    except aiohttp.ClientError, OSError, ValueError:
        raise ValueError('Exchange transport failed') from None
