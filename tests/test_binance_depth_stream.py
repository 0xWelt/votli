import asyncio
import json
from typing import TYPE_CHECKING

import pytest

from votli import create_exchange
from votli.core import models as m
from votli.exchanges.binance.streams import Depth

from tests.fixtures import spot as fx
from tests.fixtures.streams import Script
from tests.helpers import run
from tests.rest_helpers import Wire


if TYPE_CHECKING:
    from votli.core.values import Row


BOOK = {'lastUpdateId': 8, 'bids': [['4.00', '1'], ['3', '4']], 'asks': [['6', '1']]}
ACK = {'id': 1, 'result': None}


def step(first: int, last: int) -> Row:
    return {
        'e': 'depthUpdate',
        's': 'BTCUSDT',
        'E': 1789200000000,
        'U': first,
        'u': last,
        'b': [['4', '0']],
        'a': [['5.5', '1']],
    }


def test_buffer_and_rebuild(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    api = Wire(monkeypatch, 'binance', fx.ORIGINS['binance'])
    api.reply(fx.product('binance'), BOOK, BOOK | {'lastUpdateId': 20})
    ws = Script()
    ws.install(monkeypatch)
    ws.push(ACK, step(3, 6), step(7, 8), step(8, 12), step(12, 12), step(15, 17), step(19, 21))
    assert (
        run(
            fx.prefix('binance') + 'market watch-order-book --symbol BTCUSDT',
            '--limit 1 --max-events 2',
        )
        == 6
    )
    a, gap, b, done = [json.loads(s) for s in capsys.readouterr().out.splitlines()]
    assert (a['sequence'], b['sequence']) == ('12', '21')
    assert a['bids'] == [{'price': '3', 'quantity': '4'}]
    assert a['asks'] == [{'price': '5.5', 'quantity': '1'}]
    assert (a['baseUnit'], b['quantityUnit']) == ('BTC', 'base')
    assert gap['type'] == 'gap'
    assert 'bids' not in gap
    assert (done['received'], done['gaps']) == (2, 1)
    assert ws.sent.get_nowait()['params'] == ['btcusdt@depth@100ms']
    assert len(api.calls) == 3
    assert api.params()['limit'] == ['5000']


def test_reject_unrelated_snapshot(monkeypatch: pytest.MonkeyPatch) -> None:
    api = Wire(monkeypatch, 'binance', fx.ORIGINS['binance'])
    api.reply(BOOK | {'symbol': 'ABCUSDT'})
    with pytest.raises(ValueError, match='Unrelated depth snapshot'):
        asyncio.run(Depth.start('BTCUSDT', 1))


def test_invalid_range_and_crossed_book() -> None:
    book = Depth(8, [['3', '1']], [['5', '1']])
    req = m.GetOrderBook(symbol='BTCUSDT')
    with pytest.raises(ValueError, match='Missing depth'):
        book.apply(req, step(10, 11))
    with pytest.raises(ValueError, match='Missing depth'):
        book.apply(req, step(9, 8))
    with pytest.raises(ValueError, match='Unusable'):
        book.apply(req, step(9, 9) | {'b': [['6', '1']]})
    assert book.last == 8
    assert book.bids == [['3', '1']]


def test_lost_connection_during_snapshot(monkeypatch: pytest.MonkeyPatch) -> None:
    api = Wire(monkeypatch, 'binance', fx.ORIGINS['binance'])
    api.reply(fx.product('binance'))
    ws = Script()
    ws.install(monkeypatch)

    async def check() -> None:
        async def stale_snapshot(symbol: str, first: int) -> Depth:
            assert (symbol, first) == ('BTCUSDT', 8)
            ws.push(OSError('interrupted'))
            await ws.request()
            ws.push(ACK)
            return Depth(8, [['3', '1']], [['5', '1']])

        monkeypatch.setattr(Depth, 'start', staticmethod(stale_snapshot))
        async with create_exchange('binance', product='spot') as market:
            stream = market.market.watch_order_book(symbol='BTCUSDT', follow=True)
            pending = asyncio.create_task(anext(stream))
            await ws.request()
            ws.push(ACK, step(8, 10))
            event = await pending
            assert event['type'] == 'gap'
            assert 'sequence' not in event
            await stream.aclose()
        assert ws.closed == 2

    asyncio.run(check())
