"""Kalshi Predictions. Only disposable fixture keys and intercepted WebSockets."""

import asyncio
import base64
import json
import sys
from typing import TYPE_CHECKING

import pytest
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding, rsa

from votli import create_exchange
from votli.core.events import Exit
from votli.core.rest import row
from votli.exchanges.kalshi import book

from tests.fixtures import kalshi as fx
from tests.fixtures.streams import Script
from tests.helpers import run


if TYPE_CHECKING:
    from votli.core.values import Row

SECOND = 'KXEXAMPLE-27JAN01-T64.5'
CMD = fx.PREFIX + 'market watch-ticker' + fx.KEY
TS = 1789300000000
TICK: Row = {
    'market_ticker': fx.SYMBOL,
    'market_id': 'fake-market',
    'price_dollars': '0.5300',
    'yes_bid_dollars': '0.5100',
    'yes_ask_dollars': '0.5400',
    'volume_fp': '315.00',
    'open_interest_fp': '22.75',
    'yes_bid_size_fp': '30.00',
    'yes_ask_size_fp': '10.00',
    'last_trade_size_fp': '2.00',
    'ts_ms': TS,
    'other': 'sensitive',
}


def ack(name: str = 'ticker', sid: int = 7) -> Row:
    return {'id': 1, 'type': 'subscribed', 'msg': {'channel': name, 'sid': sid}}


def event(data: Row, kind: str = 'ticker', sid: int = 7) -> Row:
    return {'type': kind, 'sid': sid, 'msg': data}


def socket(monkeypatch: pytest.MonkeyPatch) -> Script:
    ws = Script()
    ws.install(monkeypatch)
    return ws


@pytest.mark.parametrize('use_rsa', [True, False])
def test_signed_request(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], *, use_rsa: bool
) -> None:
    key = fx.login(use_rsa=use_rsa)
    ws = socket(monkeypatch)
    ws.push(ack(), event(TICK), event(TICK), event(TICK | {'market_ticker': SECOND}))
    assert run(CMD, '--symbol ' + SECOND + ' --duration 3 --max-events 2') == 0
    out = capsys.readouterr().out
    assert 'sensitive' not in out
    assert 'fake-id' not in out
    first, second, final = [json.loads(s) for s in out.splitlines()]
    assert first['instId'] == fx.SYMBOL
    assert second['instId'] == SECOND
    assert 'no_bid_dollars' not in first['data'][0]
    assert first['data'][0]['yes_ask_dollars'] == '0.5400'
    assert final['received'] == 2
    assert ws.opened == ['wss://external-api-ws.kalshi.com/trade-api/ws/v2']
    assert ws.sent.get_nowait() == {
        'id': 1,
        'cmd': 'subscribe',
        'params': {'channels': ['ticker'], 'market_tickers': [fx.SYMBOL, SECOND]},
    }
    headers = row(ws.headers[0])
    assert headers['KALSHI-ACCESS-KEY'] == 'fake-id'
    material = (str(headers['KALSHI-ACCESS-TIMESTAMP']) + 'GET/trade-api/ws/v2').encode()
    sig = base64.b64decode(str(headers['KALSHI-ACCESS-SIGNATURE']))
    if isinstance(key, rsa.RSAPublicKey):
        key.verify(
            sig,
            material,
            padding.PSS(mgf=padding.MGF1(hashes.SHA256()), salt_length=32),
            hashes.SHA256(),
        )
    else:
        key.verify(sig, material)


def test_confirmed_scope(monkeypatch: pytest.MonkeyPatch) -> None:
    for io in (sys.stdout, sys.stderr):
        monkeypatch.setattr(io, 'isatty', lambda: True)
    fx.login()
    ws = socket(monkeypatch)

    async def check() -> None:
        async with create_exchange('kalshi', product='prediction') as ex:
            ticker = ex.market.watch_ticker(symbol=fx.SYMBOL, follow=True)
            ws.push(ack(), event(TICK))
            await anext(ticker)
            await ws.request()
            interest = ex.market.watch_open_interest(symbol=fx.SYMBOL, follow=True)
            ws.push(event(TICK | {'ts_ms': TS + 1}))
            quote = await asyncio.wait_for(anext(interest), 2)
            assert quote['data'] == [{'openInterest': '22.75', 'timestamp': TS + 1}]
            assert ws.sent.empty()
            assert fx.SYMBOL not in json.dumps(ex.session_status())
            fx.login()
            other = ex.market.watch_ticker(symbol=SECOND, follow=True)
            with pytest.raises(ValueError, match='identity'):
                await anext(other)
            await interest.aclose()
            await ticker.aclose()

    asyncio.run(check())


@pytest.mark.parametrize(
    'frames',
    [
        [ack('trade')],
        [{'type': 'error', 'msg': {'code': 9}}],
        [ack(), event(TICK, sid=8)],
        [ack(), event(TICK | {'market_ticker': SECOND})],
        [ack(), event(TICK | {'yes_ask_dollars': '1.5'})],
    ],
)
def test_reject_inconsistent(monkeypatch: pytest.MonkeyPatch, frames: list[Row]) -> None:
    fx.login()
    ws = socket(monkeypatch)
    ws.push(*frames)
    assert run(CMD, '--duration 2') == Exit.FAILED


def test_credential_boundary(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    ws = socket(monkeypatch)
    assert run(fx.PREFIX + 'capabilities', '') == 0
    ops = json.loads(capsys.readouterr().out)['venues']['kalshi']['commands']['market']
    assert ops['watch-ticker']['access'] == 'private_read'
    assert ops['get-ticker']['access'] == 'public_read'
    assert run(fx.PREFIX + '--transport ws market get-ticker', fx.KEY) == Exit.UNSUPPORTED
    monkeypatch.setattr(sys.stdin, 'isatty', lambda: False)
    assert run(CMD, '--duration 1') == Exit.FAILED
    assert not ws.opened


def test_resign_on_reconnect(monkeypatch: pytest.MonkeyPatch) -> None:
    for io in (sys.stdout, sys.stderr):
        monkeypatch.setattr(io, 'isatty', lambda: True)
    fx.login()
    ws = socket(monkeypatch)

    async def check() -> None:
        async with create_exchange('kalshi', product='prediction') as ex:
            stream = ex.market.watch_ticker(symbol=fx.SYMBOL, follow=True)
            ws.push(ack(), event(TICK))
            await anext(stream)
            await ws.request()
            ws.push(ConnectionError())
            assert (await asyncio.wait_for(anext(stream), 2))['type'] == 'gap'
            assert (await ws.request())['cmd'] == 'subscribe'
            ws.push(ack(sid=8), event(TICK, sid=8))
            assert (await asyncio.wait_for(anext(stream), 2))['instId'] == fx.SYMBOL
            assert len(ws.headers) == 2
            assert (
                row(ws.headers[0])['KALSHI-ACCESS-SIGNATURE']
                != row(ws.headers[1])['KALSHI-ACCESS-SIGNATURE']
            )
            await stream.aclose()

    asyncio.run(check())


PRINT: Row = {
    'market_ticker': fx.SYMBOL,
    'yes_price_dollars': '0.4600',
    'no_price_dollars': '0.5400',
    'count_fp': '3.75',
    'trade_id': 'example-1',
    'taker_side': 'no',
    'taker_outcome_side': 'no',
    'taker_book_side': 'ask',
    'is_block_trade': True,
    'ts_ms': TS,
}
TRADE_CMD = fx.PREFIX + 'market watch-trades' + fx.KEY


def trade(seq: int, **opts: object) -> Row:
    return event(PRINT | opts, 'trade') | {'seq': seq}


def test_global_sequence_and_per_market_ids(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    fx.login()
    ws = socket(monkeypatch)
    ws.push(
        ack('trade'),
        trade(3),
        trade(4, market_ticker=SECOND),
        trade(5),
        trade(7, trade_id='example-2'),
    )
    assert run(TRADE_CMD, '--symbol ' + SECOND + ' --duration 2 --max-events 3') == Exit.UNKNOWN
    a, b, gap, c, end = [json.loads(s) for s in capsys.readouterr().out.splitlines()]
    assert ws.sent.get_nowait()['params']['channels'] == ['trade']
    assert b['instId'] == SECOND
    assert a['quantityUnit'] == 'contract'
    assert a['data'][0]['count_fp'] == '3.75'
    assert a['data'][0]['no_price_dollars'] == '0.5400'
    assert a['data'][0]['taker_book_side'] == 'ask'
    assert a['data'][0]['is_block_trade'] is True
    assert gap['reason'] == 'sequence'
    assert gap['instIds'] == [fx.SYMBOL, SECOND]
    assert c['sequence'] == '7'
    assert (end['gaps'], end['received']) == (1, 3)


@pytest.mark.parametrize(
    'change',
    [{'taker_side': 'yes'}, {'count_fp': '0'}, {'no_price_dollars': '1.1'}, {'is_block_trade': 0}],
)
def test_invalid_trade(monkeypatch: pytest.MonkeyPatch, change: Row) -> None:
    fx.login()
    ws = socket(monkeypatch)
    ws.push(ack('trade'), trade(1, **change))
    assert run(TRADE_CMD, '--duration 2') == Exit.FAILED


BOOK_CMD = fx.PREFIX + 'market watch-order-book' + fx.KEY
HEADER: Row = {
    'market_ticker': fx.SYMBOL,
    'market_id': 'a56e97aa-9fdc-4f54-bce0-a4339b614a30',
    'clock': 17,
}
FULL: Row = HEADER | {
    'yes_dollars_fp': [['0.4800', '3.50'], ['0.5100', '3.75']],
    'no_dollars_fp': [['0.6200', '2.50'], ['0.5800', '3.00']],
}
DELTA: Row = HEADER | {
    'side': 'no',
    'price_dollars': '0.5800',
    'delta_fp': '-1.75',
    'clock': 22,
    'ts_ms': TS,
    'client_order_id': 'private-id',
    'subaccount': 2,
}


def depth(seq: int, payload: Row, *, delta: bool = False, sid: int = 7) -> Row:
    return event(payload, book.CHANNEL if delta else 'orderbook_snapshot', sid) | {'seq': seq}


def test_yes_priced_changes(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    fx.login()
    ws = socket(monkeypatch)
    ws.push(
        ack(book.CHANNEL),
        depth(2, FULL),
        depth(3, HEADER | {'market_ticker': SECOND, 'clock': 0, 'market_id': ''}),
        depth(4, DELTA, delta=True),
        depth(4, DELTA, delta=True),
        depth(5, DELTA | {'delta_fp': '-1.25'}, delta=True),
        depth(6, HEADER | {'clock': 30}),
    )
    assert run(BOOK_CMD, '--symbol ' + SECOND + ' --limit 1 --duration 3 --max-events 5') == 0
    assert ws.sent.get_nowait()['params'] == {
        'channels': ['orderbook_delta'],
        'market_tickers': [fx.SYMBOL, SECOND],
        'use_yes_price': True,
    }
    output = capsys.readouterr().out
    assert 'private-id' not in output
    assert 'subaccount' not in output
    first, empty, edit, remove, final, end = [json.loads(s) for s in output.splitlines()]
    assert first['priceBasis'] == 'YES'
    assert first['bids'] == [{'price': '0.5100', 'quantity': '3.75'}]
    assert first['asks'] == [{'price': '0.5800', 'quantity': '3.00'}]
    assert first['timestamp'] is None
    assert empty['instId'] == SECOND
    assert empty['warning']
    assert edit['asks'] == [{'price': '0.5800', 'quantity': '1.25'}]
    assert edit['timestamp'] == TS
    assert remove['asks'] == [{'price': '0.6200', 'quantity': '2.50'}]
    assert remove['clock'] == 22
    assert final['bids'] == []
    assert final['asks'] == []
    assert end['gaps'] == 0


def test_book_gap_requires_new_subscription(monkeypatch: pytest.MonkeyPatch) -> None:
    for io in (sys.stdout, sys.stderr):
        monkeypatch.setattr(io, 'isatty', lambda: True)
    fx.login()
    ws = socket(monkeypatch)

    async def check() -> None:
        async with create_exchange('kalshi', product='prediction') as ex:
            stream = ex.market.watch_order_book(symbol=fx.SYMBOL, follow=True)
            ws.push(ack(book.CHANNEL), depth(1, FULL))
            await anext(stream)
            await ws.request()
            ws.push(depth(3, DELTA, delta=True))
            assert (await asyncio.wait_for(anext(stream), 2))['type'] == 'gap'
            assert (await ws.request()) == {'id': 2, 'cmd': 'unsubscribe', 'params': {'sids': [7]}}
            ws.push({'type': 'unsubscribed', 'sid': 7, 'seq': 4})
            assert (await ws.request())['cmd'] == 'subscribe'
            ws.push(ack(book.CHANNEL, sid=9) | {'id': 3}, depth(1, HEADER, sid=9))
            current = await asyncio.wait_for(anext(stream), 2)
            assert current['bids'] == []
            assert current['asks'] == []
            await stream.aclose()

    asyncio.run(check())


@pytest.mark.parametrize(
    'change',
    [
        {'delta_fp': '-7'},
        {'price_dollars': '0'},
        {'side': 'buy'},
        {'clock': 17},
        {'market_id': 'other'},
    ],
)
def test_invalid_change(change: Row) -> None:
    view = book.update(None, FULL | {'sequence': 1, 'type': 'orderbook_snapshot'})
    with pytest.raises(ValueError, match=r'.+'):
        book.update(view, DELTA | {'sequence': 2, 'type': book.CHANNEL} | change)
