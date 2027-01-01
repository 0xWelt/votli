"""Exercise aiohttp through request construction, stopping before the socket."""

import asyncio
from contextlib import asynccontextmanager
from typing import TYPE_CHECKING
from unittest.mock import AsyncMock, Mock

import aiohttp
import pytest

from votli import ALL_VENUES, OKX, PRODUCTS, REGISTRY, create_exchange
from votli.auth import profiles
from votli.core.transport import Network, Pool, bind, send


if TYPE_CHECKING:
    from collections.abc import AsyncGenerator


@asynccontextmanager
async def session(name: str) -> AsyncGenerator[None]:
    product = next(iter(REGISTRY.routes(name)))
    async with create_exchange(name, product=product) as exchange:
        with exchange.scope():
            yield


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
    'origin',
    [
        'http://openapi.okx.com',
        'https://api.binance.com',
        'https://openapi.okx.com:444',
        'https://user@openapi.okx.com/',
        'https://openapi.okx.com/#frag',
    ],
)
def test_origin(origin: str) -> None:
    async def check() -> None:
        async with session('okx'):
            with pytest.raises(ValueError, match='origin'):
                await send('GET', origin, {})
            with pytest.raises(ValueError, match='origin'):
                await send('GET', 'https://openapi.okx.com/', {'Host': 'other.test'})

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
        'hyperliquid': 'api.hyperliquid.xyz',
        'aster': 'fapi.asterdex.com',
        'forecastex': 'api.ibkr.com',
        'opinion': 'openapi.opinion.trade',
        'limitless': 'api.limitless.exchange',
        'kalshi': 'external-api-read.kalshi.com',
        'polymarket': 'gamma-api.polymarket.com',
        'uniswap': 'trade-api.gateway.uniswap.org',
        'dydx': 'indexer.dydx.trade',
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


@pytest.mark.parametrize(
    ('product', 'expected'),
    [
        ('spot', None),
        ('usdt_perpetual', 'fapi'),
        ('usdc_perpetual', 'fapi'),
        ('coin_perpetual', 'dapi'),
        ('coin_futures', 'dapi'),
        ('usdt_futures', 'fapi'),
        ('option', 'eapi'),
    ],
)
def test_product_origins(product: str, expected: str | None) -> None:
    hosts = create_exchange('binance', product=product).network().hosts
    assert hosts == {'api.binance.com'} | ({expected + '.binance.com'} if expected else set())


def test_networks_belong_to_their_venue() -> None:
    for routes in PRODUCTS.values():
        for name, adapter in routes.items():
            scope = adapter.network()
            assert scope.hosts
            assert scope.account in (None, name)


def test_foreign_account_rejected_before_session() -> None:
    class Foreign(OKX):
        name = 'foreign'

    with pytest.raises(ValueError, match='account scope'):
        Foreign.network()


def test_account_isolation(monkeypatch: pytest.MonkeyPatch) -> None:
    opened = Mock(side_effect=AssertionError('Credentials must not be loaded'))
    monkeypatch.setattr(profiles, 'directory', opened)

    async def check() -> None:
        async with session('okx'):
            with pytest.raises(ValueError, match='account scope'):
                profiles.selected('binance')
            async with session('binance'):
                with pytest.raises(ValueError, match='account scope'):
                    profiles.selected('okx')
            with pytest.raises(ValueError, match='account scope'):
                profiles.selected('kucoin')
        pool = Pool(Network(frozenset({'example.test'})))
        async with pool.session:
            with bind(pool), pytest.raises(ValueError, match='account scope'):
                profiles.selected('okx')

    asyncio.run(check())
    opened.assert_not_called()
