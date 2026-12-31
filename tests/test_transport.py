"""Exercise aiohttp through request construction, stopping before the socket."""

import asyncio
from unittest.mock import AsyncMock

import aiohttp
import pytest

from votli import ALL_VENUES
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


@pytest.mark.parametrize('venue', list(ALL_VENUES))
def test_reject_cross_venue_hosts(venue: str, monkeypatch: pytest.MonkeyPatch) -> None:
    hosts = {
        'okx': 'openapi.okx.com',
        'binance': 'fapi.binance.com',
        'bybit': 'api.bybit.com',
        'bitget': 'api.bitget.com',
        'gate': 'api.gateio.ws',
        'mexc': 'api.mexc.com',
        'kucoin': 'api-futures.kucoin.com',
        'htx': 'api.hbdm.com',
        'coinbase': 'api.coinbase.com',
        'kraken': 'api.kraken.com',
    }
    assert hosts.keys() == set(ALL_VENUES)
    connect = AsyncMock(side_effect=aiohttp.ServerDisconnectedError())
    monkeypatch.setattr(aiohttp.TCPConnector, 'connect', connect)

    async def check() -> None:
        async with session(venue):
            for other, host in hosts.items():
                if other != venue:
                    with pytest.raises(ValueError, match='Invalid venue origin'):
                        await send('POST', f'https://{host}/', {'KEY': 'fake-key'})
            connect.assert_not_called()
            with pytest.raises(ValueError, match='transport failed'):
                await send('GET', f'https://{hosts[venue]}/', {})

    asyncio.run(check())
    connect.assert_awaited_once()
