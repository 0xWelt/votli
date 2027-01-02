"""One pool per exchange session. Never replay a signed request."""

import asyncio
from contextvars import ContextVar, Token
from dataclasses import dataclass

import aiohttp
from yarl import URL


POOL_LIMIT = 8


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


class Pool:
    def __init__(self, network: Network):
        self.network = network
        self.session = aiohttp.ClientSession(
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
