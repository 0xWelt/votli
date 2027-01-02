import asyncio
import time

import pytest

from votli import create_exchange
from votli.core.rest import one, rows

from tests.fixtures import spot as fx
from tests.fixtures.streams import Script
from tests.helpers import run
from tests.rest_helpers import Wire


BTC = fx.SPECS['okx']
ETH = BTC | {'instId': 'ETH-BTC', 'baseCcy': 'ETH', 'quoteCcy': 'BTC'}
ARG = {'channel': 'tickers', 'instId': 'BTC-USDT'}
ACK = {'event': 'subscribe', 'id': '1', 'arg': ARG}
TICK = {'instId': 'BTC-USDT', 'instType': 'SPOT', 'last': '12', 'askPx': '13', 'bidPx': '11'}


def test_spot_tickers(monkeypatch: pytest.MonkeyPatch) -> None:
    api = Wire(monkeypatch, 'okx', fx.ORIGINS['okx'])
    api.reply(fx.okx(ETH, BTC))
    ws = Script()
    ws.install(monkeypatch)

    async def check() -> None:
        async with create_exchange('okx', product='spot') as ex:
            other = ARG | {'instId': 'ETH-BTC'}
            tick = TICK | {'ts': str(time.time_ns() // 1_000_000)}
            ws.push(
                ACK,
                ACK | {'arg': other},
                {'arg': ARG, 'data': [tick]},
                {'arg': other, 'data': [tick | {'instId': 'ETH-BTC', 'last': '7'}]},
            )
            stream = ex.market.watch_ticker(symbol=('BTC-USDT', 'ETH-BTC'), follow=True)
            assert (await anext(stream))['product'] == 'spot'
            assert (await anext(stream))['quote'] == 'BTC'
            view = (await ex.market.get_ticker(symbol='ETH-BTC')).final
            assert view['transport'] == 'ws'
            assert one(rows(view['data']))['lastPrice'] == '7'
            assert (await ws.request())['args'] == [ARG, other]
            await stream.aclose()

    asyncio.run(check())
    assert len(api.calls) == 1
    assert api.params() == {'instType': ['SPOT']}


def test_reject_swap_ticker(monkeypatch: pytest.MonkeyPatch) -> None:
    api = Wire(monkeypatch, 'okx', fx.ORIGINS['okx'])
    api.reply(fx.product('okx'))
    ws = Script()
    ws.install(monkeypatch)
    ws.push(ACK, {'arg': ARG, 'data': [TICK | {'instType': 'SWAP', 'ts': '1789300000000'}]})
    assert run(fx.prefix('okx') + 'market watch-ticker --symbol BTC-USDT', '--duration 2') == 1
    assert run(fx.prefix('okx') + 'market watch-ticker --symbol BTC-USDT-SWAP', '') == 2
    assert len(ws.opened) == 1


@pytest.mark.parametrize('catalog', [fx.okx(), fx.okx(BTC, BTC)])
def test_invalid_product_stops_before_ws(monkeypatch: pytest.MonkeyPatch, catalog: object) -> None:
    api = Wire(monkeypatch, 'okx', fx.ORIGINS['okx'])
    api.reply(catalog)
    ws = Script()
    ws.install(monkeypatch)
    assert run(fx.prefix('okx') + 'market watch-ticker --symbol BTC-USDT', '') != 0
    assert not ws.opened


def test_spot_trades_preserve_native_count(monkeypatch: pytest.MonkeyPatch) -> None:
    api = Wire(monkeypatch, 'okx', fx.ORIGINS['okx'])
    api.reply(fx.okx(ETH))
    ws = Script()
    ws.install(monkeypatch)
    arg = {'channel': 'trades', 'instId': 'ETH-BTC'}
    trade = {
        'instId': 'ETH-BTC',
        'tradeId': '123',
        'px': '0.03',
        'sz': '2.5',
        'side': 'buy',
        'count': '3',
        'ts': '1789300000000',
    }
    ws.push(
        ACK | {'arg': arg},
        {'arg': arg, 'data': [trade, trade, trade | {'tradeId': '124'}]},
    )

    async def check() -> None:
        async with create_exchange('okx', product='spot') as ex:
            stream = ex.market.watch_trades(symbol='ETH-BTC', follow=True)
            first = await anext(stream)
            assert (first['quantityUnit'], first['baseUnit'], first['quoteUnit']) == (
                'base',
                'ETH',
                'BTC',
            )
            tick = one(rows(first['data']))
            assert (tick['tradeId'], tick['quantity'], tick['count']) == ('123', '2.5', 3)
            assert one(rows((await anext(stream))['data']))['tradeId'] == '124'
            assert (await ws.request())['args'] == [arg]
            await stream.aclose()

    asyncio.run(check())
