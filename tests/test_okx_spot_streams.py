import asyncio
import time

import pytest

from votli import create_exchange
from votli.core.events import Exit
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


def test_spot_books_use_base_and_exact_depth(monkeypatch: pytest.MonkeyPatch) -> None:
    api = Wire(monkeypatch, 'okx', fx.ORIGINS['okx'])
    api.reply(fx.okx(ETH))
    ws = Script()
    ws.install(monkeypatch)
    arg = {'channel': 'books', 'instId': 'ETH-BTC'}

    async def check() -> None:
        async with create_exchange('okx', product='spot') as ex:
            first = {
                'bids': [['0.03', '1'], ['0.02', '2']],
                'asks': [['0.04', '3']],
                'ts': str(time.time_ns() // 1_000_000),
                'prevSeqId': -1,
                'seqId': 13,
            }
            update = first | {'bids': [['0.03', '0']], 'asks': [], 'prevSeqId': 13, 'seqId': 15}
            ws.push(
                ACK | {'arg': arg},
                {'arg': arg, 'action': 'snapshot', 'data': [first]},
                {'arg': arg, 'action': 'update', 'data': [update]},
            )
            stream = ex.market.watch_order_book(symbol='ETH-BTC', limit=1, follow=True)
            assert (await anext(stream))['bids'] == [{'price': '0.03', 'quantity': '1'}]
            assert (await anext(stream))['sequence'] == '15'
            view = (await ex.market.get_order_book(symbol='ETH-BTC', limit=1)).final
            assert view['transport'] == 'ws'
            assert (view['quantityUnit'], view['baseUnit'], view['quoteUnit']) == (
                'base',
                'ETH',
                'BTC',
            )
            assert view['bids'] == [{'price': '0.02', 'quantity': '2'}]
            assert (await ws.request())['args'] == [arg]
            await stream.aclose()

    asyncio.run(check())
    assert len(api.calls) == 1
    assert (
        run(fx.prefix('okx') + 'market watch-order-book --symbol BTC-USDT --limit 401', '')
        == Exit.UNSUPPORTED
    )
    assert len(ws.opened) == 1


def test_native_spot_candles(monkeypatch: pytest.MonkeyPatch) -> None:
    api = Wire(monkeypatch, 'okx', fx.ORIGINS['okx'])
    api.reply(fx.okx(ETH))
    ws = Script()
    ws.install(monkeypatch)
    arg = {'channel': 'candle1s', 'instId': 'ETH-BTC'}
    bar = ['1789300000000', '0.03', '0.04', '0.02', '0.03', '2.5', '0.075', '0.075']
    ws.push(ACK | {'arg': arg}, {'arg': arg, 'data': [[*bar, '0'], [*bar, '1']]})

    async def check() -> None:
        async with create_exchange('okx', product='spot') as ex:
            stream = ex.market.watch_candles(symbol='ETH-BTC', interval='1s', follow=True)
            first = await anext(stream)
            assert (first['baseUnit'], first['quoteUnit']) == ('ETH', 'BTC')
            item = one(rows(first['data']))
            assert (item['volume'], item['quoteVolume'], item['closed']) == ('2.5', '0.075', False)
            assert one(rows((await anext(stream))['data']))['closed'] is True
            assert (await ws.request())['args'] == [arg]
            await stream.aclose()

    asyncio.run(check())
    cmd = fx.prefix('okx') + 'market watch-candles --symbol ETH-BTC'
    assert run(cmd, '--interval 7m') == Exit.UNSUPPORTED
    assert ws.opened == ['wss://ws.okx.com/ws/v5/business']
    assert len(api.calls) == 1
