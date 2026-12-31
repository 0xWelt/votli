"""Exercise aiohttp through request construction, stopping before the socket."""

import asyncio
from unittest.mock import AsyncMock

import aiohttp
import pytest

from votli.transport import send, session


@pytest.mark.parametrize('method', ['GET', 'POST', 'PUT', 'DELETE'])
def test_single_attempt(method: str, monkeypatch: pytest.MonkeyPatch) -> None:
    connect = AsyncMock(side_effect=aiohttp.ServerDisconnectedError())
    monkeypatch.setattr(aiohttp.TCPConnector, 'connect', connect)

    async def check() -> None:
        async with session('binance'):
            with pytest.raises(ValueError, match='transport failed'):
                await send(method, 'https://fapi.binance.com/fapi/v1/order?ids=%5B1%2C2%5D', {})

    asyncio.run(check())
    connect.assert_awaited_once()
    assert connect.await_args is not None
    request = connect.await_args.args[0]
    assert request.url.raw_query_string == 'ids=%5B1%2C2%5D'
    assert request.proxy is None
    assert request.ssl is True


@pytest.mark.parametrize(
    'origin', ['http://openapi.okx.com', 'https://api.binance.com', 'https://openapi.okx.com:444']
)
def test_origin(origin: str) -> None:
    async def check() -> None:
        async with session('okx'):
            with pytest.raises(ValueError, match='origin'):
                await send('GET', origin, {})

    asyncio.run(check())
