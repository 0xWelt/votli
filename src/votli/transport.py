"""One pool per exchange session. Never replay a signed request."""

import asyncio
from contextlib import asynccontextmanager
from contextvars import ContextVar, Token
from dataclasses import dataclass
from typing import TYPE_CHECKING

import aiohttp
from yarl import URL


if TYPE_CHECKING:
    from collections.abc import AsyncGenerator


@dataclass(frozen=True, repr=False)
class Response:
    status: int
    content: bytes


class Pool:
    def __init__(self, venue: str):
        self.venue = venue
        self.session = aiohttp.ClientSession(
            connector=aiohttp.TCPConnector(limit=8, limit_per_host=8),
            trust_env=False,
            cookie_jar=aiohttp.DummyCookieJar(),
            timeout=aiohttp.ClientTimeout(total=10, connect=5),
        )
        self.gate = asyncio.Lock()
        self.next_start = 0.0

    async def pace(self) -> None:
        # Conservative per-session pacing. Exchange-specific quotas still apply.
        async with self.gate:
            loop = asyncio.get_running_loop()
            await asyncio.sleep(max(0.0, self.next_start - loop.time()))
            self.next_start = loop.time() + 0.05


_pool: ContextVar[Pool] = ContextVar('pool')


def bind(pool: Pool) -> Token[Pool]:
    return _pool.set(pool)


@asynccontextmanager
async def session(venue: str) -> AsyncGenerator[None]:
    pool = Pool(venue)
    async with pool.session:
        with _pool.set(pool):
            yield


async def send(method: str, url: str, headers: dict[str, str], body: bytes = b'') -> Response:
    pool = _pool.get()
    target = URL(url, encoded=True)
    hosts = {
        'okx': {'openapi.okx.com'},
        'binance': {'api.binance.com', 'fapi.binance.com', 'dapi.binance.com', 'eapi.binance.com'},
        'bybit': {'api.bybit.com'},
        'gate': {'api.gateio.ws'},
        'bitget': {'api.bitget.com'},
        'mexc': {'api.mexc.com'},
        'kucoin': {'api-futures.kucoin.com', 'api.kucoin.com'},
        'htx': {'api.hbdm.com', 'api.huobi.pro'},
        'coinbase': {'api.coinbase.com'},
        'kraken': {'api.kraken.com'},
    }
    if target.scheme != 'https' or target.host not in hosts[pool.venue] or target.port != 443:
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

    await pool.pace()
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
