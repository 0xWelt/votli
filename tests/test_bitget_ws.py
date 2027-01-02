"""Classic V2 public wire fixtures."""

import asyncio
import time
from typing import TYPE_CHECKING

import pytest

from votli import create_exchange
from votli.core.events import Exit
from votli.core.rest import one, rows
from votli.exchanges.bitget import streams

from tests.fixtures import bitget as fx
from tests.fixtures.streams import Script
from tests.helpers import run
from tests.rest_helpers import Wire


if TYPE_CHECKING:
    from votli.core.values import Row


BTC = fx.SYMBOL
ETH = 'ETHUSDT'
TS = '1789300000000'
TRADE: Row = {'tradeId': '88', 'ts': TS, 'price': '12', 'size': '3', 'side': 'sell'}


def setup(monkeypatch: pytest.MonkeyPatch, *products: Row) -> Script:
    rest = Wire(monkeypatch, 'bitget', 'api.bitget.com')
    rest.reply(*(fx.reply([item]) for item in products or (fx.PRODUCT,)))
    ws = Script()
    ws.install(monkeypatch)
    return ws


def arg(channel: str, symbol: str = BTC) -> Row:
    return {'instType': 'USDT-FUTURES', 'channel': channel, 'instId': symbol}


def ack(channel: str, symbol: str = BTC) -> Row:
    return {'event': 'subscribe', 'arg': arg(channel, symbol)}


def packet(channel: str, data: object, symbol: str = BTC, *, action: str = 'snapshot') -> Row:
    return {'action': action, 'arg': arg(channel, symbol), 'data': data, 'ts': int(TS)}


def test_topic_confirmations_and_heartbeat(monkeypatch: pytest.MonkeyPatch) -> None:
    ws = setup(monkeypatch, fx.PRODUCT, fx.PRODUCT | {'symbol': ETH, 'baseCoin': 'ETH'})
    monkeypatch.setattr(streams.PUBLIC, 'ping_interval', 0.02)
    ws.push(ack('trade', ETH), packet('trade', [TRADE, TRADE], ETH, action='update'))

    async def check() -> None:
        async with create_exchange('bitget') as ex:
            stream = ex.market.watch_trades(symbol=(BTC, ETH), follow=True)
            first = asyncio.create_task(anext(stream))
            assert await ws.request() == {
                'op': 'subscribe',
                'args': [arg('trade'), arg('trade', ETH)],
            }
            assert await ws.request() == {'text': 'ping'}
            assert not first.done()
            ws.push('pong', ack('trade'), packet('trade', [TRADE], action='update'))
            eth = await first
            assert eth['instId'] == ETH
            assert one(rows(eth['data']))['takerSide'] == 'sell'
            assert (await anext(stream))['instId'] == BTC
            await stream.aclose()

    asyncio.run(check())
    assert ws.opened == ['wss://ws.bitget.com/v2/ws/public']


@pytest.mark.parametrize('mismatch', [{'instType': 'SPOT'}, {'instId': ETH}, {'channel': 'ticker'}])
def test_ambiguous_ack(monkeypatch: pytest.MonkeyPatch, mismatch: Row) -> None:
    ws = setup(monkeypatch)
    ws.push({'event': 'subscribe', 'arg': arg('trade') | mismatch}, packet('trade', [TRADE]))
    assert run(fx.PREFIX + 'market watch-trades --symbol ' + BTC, '--duration 2') == Exit.FAILED


def test_oversized_request_before_network(monkeypatch: pytest.MonkeyPatch) -> None:
    ws = setup(monkeypatch)
    symbols = ' '.join('--symbol ' + '币' * 30 + str(i) + 'USDT' for i in range(32))
    assert run(fx.PREFIX + 'market watch-trades ' + symbols, '') == Exit.UNSUPPORTED
    assert not ws.opened


TICK: Row = fx.TICKER | {
    'instId': BTC,
    'symbolType': '1',
    'indexPrice': '99998.73',
    'fundingRate': '0.0001',
    'holdingAmount': '350.3',
    'bidPr': '99999',
    'askPr': '100001',
    'ts': TS,
}


def test_perpetual_ticker_views(monkeypatch: pytest.MonkeyPatch) -> None:
    ws = setup(monkeypatch, *[fx.PRODUCT] * 5)

    async def check() -> None:
        async with create_exchange('bitget') as ex:
            for watch, read, key, expected in (
                (ex.market.watch_ticker, ex.market.get_ticker, 'lastPrice', '100000'),
                (ex.market.watch_index_price, ex.market.get_index_price, 'price', '99998.73'),
                (ex.market.watch_mark_price, ex.market.get_mark_price, 'price', '100001'),
                (
                    ex.market.watch_open_interest,
                    ex.market.get_open_interest,
                    'openInterest',
                    '350.3',
                ),
                (ex.market.watch_funding_rate, ex.market.get_funding_rate, 'rate', '0.0001'),
            ):
                stamp = time.time_ns() // 1_000_000
                tick = TICK | {'ts': str(stamp), 'nextFundingTime': str(stamp + 30_000)}
                ws.push(ack('ticker'), packet('ticker', [tick]))
                stream = watch(symbol=BTC, follow=True)
                assert one(rows((await anext(stream))['data']))[key] == expected
                view = (await read(symbol=BTC)).final
                assert view['transport'] == 'ws'
                assert one(rows(view['data']))[key] == expected
                await stream.aclose()

    asyncio.run(check())


@pytest.mark.parametrize(
    'bad', [{'symbolType': '2'}, {'instId': ETH}, {'symbol': ETH}, {'holdingAmount': None}]
)
def test_ticker_scope(monkeypatch: pytest.MonkeyPatch, bad: Row) -> None:
    ws = setup(monkeypatch)
    ws.push(ack('ticker'), packet('ticker', [TICK | bad]))
    assert (
        run(fx.PREFIX + 'market watch-open-interest --symbol ' + BTC, '--duration 2') == Exit.FAILED
    )


BOOK: Row = {'bids': [['12', '1']], 'asks': [['13', '2']], 'seq': 8, 'pseq': 0, 'ts': TS}


@pytest.mark.parametrize(
    ('limit', 'channel'),
    [(1, 'books1'), (5, 'books5'), (15, 'books15'), (50, 'books'), (100, 'books')],
)
def test_native_book(monkeypatch: pytest.MonkeyPatch, limit: int, channel: str) -> None:
    ws = setup(monkeypatch)

    async def check() -> None:
        async with create_exchange('bitget') as ex:
            ws.push(
                ack(channel), packet(channel, [BOOK | {'ts': str(time.time_ns() // 1_000_000)}])
            )
            feed = ex.market.watch_order_book(symbol=BTC, limit=limit, follow=True)
            item = await anext(feed)
            assert item['nativeChannel'] == channel
            assert item['sequence'] == '8'
            assert (await ws.request())['args'] == [arg(channel)]
            view = (await ex.market.get_order_book(symbol=BTC, limit=limit)).final
            assert view['transport'] == 'ws'
            assert view['bids'] == [{'price': '12', 'quantity': '1'}]
            await feed.aclose()

    asyncio.run(check())
    assert (
        run(fx.PREFIX + 'market watch-order-book --symbol ' + BTC, '--limit 3') == Exit.UNSUPPORTED
    )


def test_full_book_requires_contiguous_native_sequence() -> None:
    state = streams.depth(None, packet('books', [BOOK]))
    update = BOOK | {'pseq': '8', 'seq': 55, 'bids': [['12', '0'], ['11', '3']], 'asks': []}
    event = packet('books', [update], action='update')
    after = streams.depth(state, event)
    assert after
    assert after['bids'] == [['11', '3']]
    with pytest.raises(ValueError, match='Missing Bitget depth'):
        streams.depth(after, event)
    with pytest.raises(ValueError, match='complete Bitget snapshot'):
        streams.depth(state, packet('books1', [update], action='update'))


def test_candle_updates_without_finality(monkeypatch: pytest.MonkeyPatch) -> None:
    ws = setup(monkeypatch)
    channel = 'candle1Mutc'
    bar = ['1798761600000', '20', '22', '18', '20', '2', '40', '39.99']
    later = [*bar[:4], '21', '3', '61', '60.99']
    ws.push(ack(channel), packet(channel, [bar, bar, later], action='update'))

    async def check() -> None:
        async with create_exchange('bitget') as ex:
            stream = ex.market.watch_candles(symbol=BTC, interval='1M', follow=True)
            first = one(rows((await anext(stream))['data']))
            assert (first['volume'], first['quoteVolume'], first['closed']) == ('2', '40', None)
            assert one(rows((await anext(stream))['data']))['close'] == '21'
            assert (await ws.request())['args'] == [arg(channel)]
            await stream.aclose()

    asyncio.run(check())
    assert (
        run(fx.PREFIX + 'market watch-candles --symbol ' + BTC, '--interval 3m') == Exit.UNSUPPORTED
    )
    assert len(ws.opened) == 1


SCOPE = {'instType': 'usdt-futures', 'topic': 'liquidation'}
LIQ_ACK = {'event': 'subscribe', 'arg': SCOPE}
LIQ: Row = {'symbol': BTC, 'side': 'sell', 'amount': '21.6', 'price': '12', 'ts': TS}


def test_v3_liquidation_amount_is_quote(monkeypatch: pytest.MonkeyPatch) -> None:
    ws = setup(monkeypatch)
    cmd = fx.PREFIX + 'market watch-liquidations'
    assert run(cmd, '--symbol BTCUSDT') == Exit.UNSUPPORTED
    assert not ws.opened
    ws.push(
        LIQ_ACK,
        {
            'arg': SCOPE,
            'action': 'update',
            'ts': int(TS),
            'data': [LIQ, LIQ | {'side': 'buy', 'symbol': ETH}],
        },
    )

    async def check() -> None:
        async with create_exchange('bitget') as ex:
            stream = ex.market.watch_liquidations(follow=True)
            first = await anext(stream)
            assert (first['quantityUnit'], first['quoteUnit'], first['sampled']) == (
                'quote',
                'USDT',
                True,
            )
            item = one(rows(first['data']))
            assert item['positionSide'] == 'short'
            assert item['quoteAmount'] == '21.6'
            assert 'quantity' not in item
            second = await anext(stream)
            assert second['instId'] == ETH
            assert one(rows(second['data']))['positionSide'] == 'long'
            assert (await ws.request()) == {'op': 'subscribe', 'args': [SCOPE]}
            await stream.aclose()

    asyncio.run(check())
    assert ws.opened == ['wss://ws.bitget.com/v3/ws/public']


def test_liquidation_scope_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    ws = setup(monkeypatch)
    ws.push(LIQ_ACK | {'arg': SCOPE | {'instType': 'coin-futures'}})
    assert run(fx.PREFIX + 'market watch-liquidations', '--duration 2') == Exit.FAILED
