"""Native V5 public packets only."""

import asyncio
import time
from inspect import signature
from typing import TYPE_CHECKING

import pytest

from votli import create_exchange
from votli.core.events import Exit
from votli.core.rest import one, rows
from votli.exchanges.bybit import streams

from tests.fixtures import bybit as fx
from tests.fixtures.streams import Script
from tests.helpers import run
from tests.rest_helpers import Wire


if TYPE_CHECKING:
    from votli.core.values import Row


BTC = fx.SYMBOL
ETH = 'ETHUSDT'
ACK = {'req_id': '1', 'op': 'subscribe', 'success': True}
TS = 1780000000123
PRINT: Row = {
    'T': TS,
    's': BTC,
    'S': 'Buy',
    'v': '0.2',
    'p': '12.3',
    'i': 'abc-123',
    'BT': False,
    'seq': 5,
}


def setup(monkeypatch: pytest.MonkeyPatch, *items: Row) -> Script:
    rest = Wire(monkeypatch, 'bybit', 'api.bybit.com')
    rest.reply(*(fx.page(item) for item in items or (fx.PRODUCT,)))
    ws = Script()
    ws.install(monkeypatch)
    return ws


def packet(channel: str, symbol: str, data: object) -> Row:
    return {'topic': channel + '.' + symbol, 'type': 'snapshot', 'ts': TS, 'data': data}


def test_trade_packets_and_multi_target(monkeypatch: pytest.MonkeyPatch) -> None:
    ws = setup(monkeypatch, fx.PRODUCT, fx.PRODUCT | {'symbol': ETH, 'baseCoin': 'ETH'})
    ws.push(
        packet('publicTrade', BTC, [PRINT, PRINT, PRINT | {'i': 'second'}]),
        ACK,
        packet('publicTrade', ETH, [PRINT | {'s': ETH, 'BT': True}]),
    )

    async def check() -> None:
        async with create_exchange('bybit') as ex:
            stream = ex.market.watch_trades(symbol=(BTC, ETH), follow=True)
            first = await anext(stream)
            assert first['quantityUnit'] == 'base'
            assert one(rows(first['data']))['takerSide'] == 'buy'
            assert one(rows((await anext(stream))['data']))['tradeId'] == 'second'
            last = await anext(stream)
            assert last['instId'] == ETH
            assert one(rows(last['data']))['blockTrade'] is True
            assert await ws.request() == {
                'req_id': '1',
                'op': 'subscribe',
                'args': ['publicTrade.BTCUSDT', 'publicTrade.ETHUSDT'],
            }
            await stream.aclose()

    asyncio.run(check())
    assert ws.opened == ['wss://stream.bybit.com/v5/public/linear']


@pytest.mark.parametrize('denied', [True, False])
def test_trade_scope(monkeypatch: pytest.MonkeyPatch, denied: bool) -> None:
    ws = setup(monkeypatch)
    if denied:
        ws.push(packet('publicTrade', BTC, [PRINT]), ACK | {'success': False})
    else:
        ws.push(ACK, packet('publicTrade', BTC, [PRINT | {'s': ETH}]))
    assert run(fx.PREFIX + 'market watch-trades --symbol ' + BTC, '--duration 2') == Exit.FAILED


def test_trade_rejects_other_product(monkeypatch: pytest.MonkeyPatch) -> None:
    ws = setup(monkeypatch, fx.PRODUCT | {'contractType': 'LinearFutures'})
    assert run(fx.PREFIX + 'market watch-trades --symbol ' + BTC, '') == Exit.UNSUPPORTED
    assert not ws.opened


TICK: Row = {
    'symbol': BTC,
    'markPrice': '12',
    'lastPrice': '11',
    'indexPrice': '13',
    'bid1Price': '10',
    'ask1Price': '12',
    'fundingRate': '-0.01',
    'openInterest': '43',
    'singleOpenInterest': '19',
    'openInterestValue': '520',
    'singleOpenInterestValue': '230',
}


def test_shared_ticker_snapshot_and_delta(monkeypatch: pytest.MonkeyPatch) -> None:
    ws = setup(monkeypatch, *[fx.PRODUCT] * 5)

    async def check() -> None:
        async with create_exchange('bybit') as ex:
            stamp = time.time_ns() // 1_000_000
            tick = TICK | {'nextFundingTime': str(stamp + 50_000)}
            ws.push(packet('tickers', BTC, tick) | {'cs': 1, 'ts': stamp}, ACK)
            streams_ = (
                ex.market.watch_ticker(symbol=BTC, follow=True),
                ex.market.watch_mark_price(symbol=BTC, follow=True),
                ex.market.watch_index_price(symbol=BTC, follow=True),
                ex.market.watch_funding_rate(symbol=BTC, follow=True),
                ex.market.watch_open_interest(symbol=BTC, follow=True),
            )
            quote, mark, index, rate, oi = [one(rows((await anext(s))['data'])) for s in streams_]
            assert quote['lastPrice'] == '11'
            assert (mark['price'], index['price'], rate['rate']) == ('12', '13', '-0.01')
            assert (oi['scope'], oi['openInterest'], oi['singleSideOpenInterest']) == (
                'both_sides',
                '43',
                '19',
            )
            assert (await ws.request())['args'] == ['tickers.BTCUSDT']
            assert ws.sent.empty()
            ws.push(
                packet('tickers', BTC, {'symbol': BTC, 'markPrice': '14'})
                | {'type': 'delta', 'cs': 98, 'ts': stamp + 5}
            )
            assert one(rows((await anext(streams_[0]))['data']))['lastPrice'] == '11'
            assert one(rows((await anext(streams_[1]))['data']))['price'] == '14'
            view = (await ex.market.get_mark_price(symbol=BTC)).final
            assert view['transport'] == 'ws'
            assert one(rows(view['data']))['price'] == '14'
            for stream in streams_:
                await stream.aclose()

    asyncio.run(check())
    assert len(ws.opened) == 1


def test_delta_needs_matching_snapshot() -> None:
    first = packet('tickers', BTC, TICK) | {'cs': 10}
    delta = first | {'type': 'delta', 'cs': 11}
    with pytest.raises(ValueError, match='snapshot'):
        streams.merge_ticker(None, delta)
    actual = streams.merge_ticker(None, first)
    with pytest.raises(ValueError, match='Out of order'):
        streams.merge_ticker(actual, delta | {'cs': 9})
    with pytest.raises(ValueError, match='scope'):
        streams.merge_ticker(actual, delta | {'data': {'symbol': ETH}})


def test_ticker_no_synthetic_index(monkeypatch: pytest.MonkeyPatch) -> None:
    ws = setup(monkeypatch)
    ws.push(ACK, packet('tickers', BTC, {'symbol': BTC, 'lastPrice': '12'}) | {'cs': 10})
    assert (
        run(fx.PREFIX + 'market watch-index-price --symbol ' + BTC, '--duration 2') == Exit.FAILED
    )


BOOK: Row = {'s': BTC, 'b': [['12', '1']], 'a': [['13', '2']], 'u': 10, 'seq': 301}


def test_bybit_book_defaults(monkeypatch: pytest.MonkeyPatch) -> None:
    ws = setup(monkeypatch, fx.PRODUCT, fx.PRODUCT)
    first = packet('orderbook.1', BTC, BOOK)
    cmd = fx.PREFIX + 'market watch-order-book --symbol ' + BTC
    assert run(cmd, '--limit 5') == Exit.UNSUPPORTED
    assert not ws.opened
    ws.push(ACK, first)
    assert run(cmd, '--duration 2') == 0
    assert ws.sent.get_nowait()['args'] == ['orderbook.1.BTCUSDT']

    async def check() -> None:
        async with create_exchange('bybit') as ex:
            ws.push(ACK, first | {'ts': time.time_ns() // 1_000_000})
            assert signature(ex.market.watch_order_book).parameters['limit'].default == 1
            live = ex.market.watch_order_book(symbol=BTC, follow=True)
            assert (await anext(live))['limit'] == 1
            assert (await ex.market.get_order_book(symbol=BTC, limit=1)).final['transport'] == 'ws'
            await live.aclose()

    asyncio.run(check())


def test_bybit_delta_uses_native_update_id() -> None:
    first = packet('orderbook.50', BTC, BOOK)
    book = streams.depth(None, first)
    change = BOOK | {'u': 11, 'seq': 307, 'b': [['12', '0'], ['11', '3']], 'a': []}
    delta = first | {'type': 'delta', 'data': change}
    changed = streams.depth(book, delta)
    assert changed['bids'] == [['11', '3']]
    assert changed['asks'] == [['13', '2']]
    after_reset = streams.depth(changed, first | {'data': BOOK | {'u': 1}})
    assert after_reset['bids'] == [['12', '1']]
    with pytest.raises(ValueError, match='Missing'):
        streams.depth(after_reset, delta)
    with pytest.raises(ValueError, match='Invalid orderbook'):
        streams.depth(book, delta | {'data': change | {'s': ETH}})


BAR: Row = {
    'start': 1798761600000,
    'end': 1801439999999,
    'interval': 'M',
    'open': '12',
    'high': '14',
    'low': '10',
    'close': '11',
    'volume': '20',
    'turnover': '212',
    'confirm': False,
}


def test_native_month_and_finality(monkeypatch: pytest.MonkeyPatch) -> None:
    ws = setup(monkeypatch)
    ws.push(ACK, packet('kline.M', BTC, [BAR, BAR, BAR | {'confirm': True}, BAR]))

    async def check() -> None:
        async with create_exchange('bybit') as ex:
            stream = ex.market.watch_candles(symbol=BTC, interval='1M', follow=True)
            event = await anext(stream)
            item = one(rows(event['data']))
            assert (event['baseUnit'], event['quoteUnit'], event['interval']) == (
                'BTC',
                'USDT',
                '1M',
            )
            assert (item['volume'], item['quoteVolume'], item['closed']) == ('20', '212', False)
            assert one(rows((await anext(stream))['data']))['closed'] is True
            assert (await ws.request())['args'] == ['kline.M.BTCUSDT']
            await stream.aclose()

    asyncio.run(check())
    assert (
        run(fx.PREFIX + 'market watch-candles --symbol ' + BTC, '--interval 2m') == Exit.UNSUPPORTED
    )
    assert len(ws.opened) == 1


@pytest.mark.parametrize('bad', [{'interval': '1'}, {'end': 1798761600000}, {'confirm': 'true'}])
def test_bad_bar(bad: Row) -> None:
    with pytest.raises(ValueError, match='Invalid Bybit kline'):
        streams.bar(BAR | bad, 'M')


LIQ: Row = {'T': TS, 's': BTC, 'S': 'Buy', 'v': '1', 'p': '80'}


def test_liquidations_position_side_and_bankruptcy(monkeypatch: pytest.MonkeyPatch) -> None:
    ws = setup(monkeypatch)
    assert run(fx.PREFIX + 'market watch-liquidations', '') == Exit.UNSUPPORTED
    assert not ws.opened
    ws.push(ACK, packet('allLiquidation', BTC, [LIQ, LIQ | {'S': 'Sell'}]))

    async def check() -> None:
        async with create_exchange('bybit') as ex:
            feed = ex.market.watch_liquidations(symbol=BTC)
            event = await anext(feed)
            assert event['nativeScope'] == 'symbol'
            first, second = rows(event['data'])
            assert first['positionSide'] == 'long'
            assert second['positionSide'] == 'short'
            assert first['priceType'] == 'bankruptcy'
            assert first['price'] == '80'
            assert 'side' not in first
            assert (await ws.request())['args'] == ['allLiquidation.BTCUSDT']
            await feed.aclose()

    asyncio.run(check())


@pytest.mark.parametrize('bad', [{'S': 'buy'}, {'s': ETH}, {'v': '0'}, {'p': '0'}])
def test_bad_liquidation(monkeypatch: pytest.MonkeyPatch, bad: Row) -> None:
    ws = setup(monkeypatch)
    ws.push(ACK, packet('allLiquidation', BTC, [LIQ, LIQ | bad]))
    assert (
        run(fx.PREFIX + 'market watch-liquidations --symbol ' + BTC, '--duration 2') == Exit.FAILED
    )
