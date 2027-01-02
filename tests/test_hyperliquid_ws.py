"""Offline HyperCore spot and perpetual subscriptions."""

import asyncio
import json
import time
from typing import TYPE_CHECKING

import pytest

from votli import create_exchange
from votli.core.events import Exit
from votli.exchanges.hyperliquid import streams

from tests.fixtures.hyperliquid import BOOK, CASH, META, PERP, SPOT
from tests.fixtures.streams import Script
from tests.helpers import run
from tests.rest_helpers import Wire


if TYPE_CHECKING:
    from votli.core.values import Row


TS = 1789300000000
TRADE: Row = {'coin': 'BTC', 'time': TS, 'side': 'B', 'px': '23.4', 'sz': '0.04', 'tid': 25}


def setup(monkeypatch: pytest.MonkeyPatch, *, spot: bool = False) -> Script:
    api = Wire(monkeypatch, 'hyperliquid', 'api.hyperliquid.xyz')
    api.reply(SPOT if spot else META)
    ws = Script()
    ws.install(monkeypatch)
    return ws


def ack(channel: str, coin: str, **opts: object) -> Row:
    return {
        'channel': 'subscriptionResponse',
        'data': {
            'method': 'subscribe',
            'subscription': {'type': channel, 'coin': coin, **opts},
        },
    }


@pytest.mark.parametrize(('prefix', 'coin', 'asset'), [(PERP, 'BTC', 0), (CASH, '@107', 10107)])
def test_trades(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    prefix: str,
    coin: str,
    asset: int,
) -> None:
    ws = setup(monkeypatch, spot=prefix == CASH)
    first = TRADE | {'coin': coin, 'users': ['buyer', 'seller']}
    approval = ack('trades', coin)
    ws.push(
        {'channel': 'pong'},
        {'channel': 'trades', 'data': [first, first, first | {'time': TS + 1, 'side': 'A'}]},
        approval,
    )
    assert run(prefix + 'market watch-trades', f'--symbol {coin} --duration 2 --max-events 2') == 0
    line, later, final = [json.loads(s) for s in capsys.readouterr().out.splitlines()]
    assert ws.opened == [streams.PUBLIC.endpoint]
    assert ws.sent.get_nowait() == approval['data']
    assert line['instId'] == coin
    assert line['assetId'] == asset
    assert line['quantityUnit'] == 'base'
    assert line['data'] == [
        {
            'tradeId': '25',
            'timestamp': TS,
            'price': '23.4',
            'quantity': '0.04',
            'side': 'B',
        }
    ]
    assert later['data'][0]['timestamp'] == TS + 1
    assert final['received'] == 2


def test_reject_wrong_coin(monkeypatch: pytest.MonkeyPatch) -> None:
    ws = setup(monkeypatch)
    cmd = PERP + 'market watch-trades --duration 1'
    assert run(cmd, '--symbol BTC --symbol ETH') == Exit.UNSUPPORTED
    assert run(cmd, '--symbol OLD') == Exit.FAILED
    assert not ws.opened


@pytest.mark.parametrize(
    'frame',
    [
        ack('trades', 'ETH'),
        {'channel': 'error', 'data': 'invalid subscription'},
        {'channel': 'trades', 'data': [TRADE | {'side': 'X'}]},
    ],
)
def test_reject_mismatch(monkeypatch: pytest.MonkeyPatch, frame: Row) -> None:
    ws = setup(monkeypatch)
    if frame['channel'] == 'trades':
        ws.push(ack('trades', 'BTC'))
    ws.push(frame)
    assert run(PERP + 'market watch-trades', '--symbol BTC --duration 1') == Exit.FAILED


CTX = {
    'markPx': '103.54',
    'midPx': None,
    'oraclePx': '103.7',
    'funding': '-0.012',
    'openInterest': '12.05',
}
CONTEXT = 'activeAssetCtx'


@pytest.mark.parametrize(
    ('name', 'field', 'expected'),
    [
        ('ticker', 'oraclePx', '103.7'),
        ('mark-price', 'price', '103.54'),
        ('funding-rate', 'rate', '-0.012'),
        ('open-interest', 'openInterest', '12.05'),
    ],
)
def test_perp_context(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    name: str,
    field: str,
    expected: str,
) -> None:
    ws = setup(monkeypatch)
    ws.push(ack(CONTEXT, 'BTC'), {'channel': CONTEXT, 'data': {'coin': 'BTC', 'ctx': CTX}})
    assert run(PERP + 'market watch-' + name, '--symbol BTC --duration 2 --max-events 1') == 0
    event = json.loads(capsys.readouterr().out.splitlines()[0])
    data = event['data'][0]
    assert data[field] == expected
    assert data.get('timestamp') is None
    assert data.get('nextFundingTime') is None
    assert 'indexPrice' not in data
    assert ws.sent.get_nowait()['subscription'] == {'type': CONTEXT, 'coin': 'BTC'}
    assert run(PERP + '--transport ws market get-' + name, '--symbol BTC') == Exit.UNSUPPORTED


@pytest.mark.parametrize(
    ('channel', 'inner', 'outcome'),
    [
        ('activeSpotAssetCtx', '@107', Exit.OK),
        (CONTEXT, '@107', Exit.FAILED),
        ('activeSpotAssetCtx', 'BTC', Exit.FAILED),
    ],
)
def test_spot_context(
    monkeypatch: pytest.MonkeyPatch, channel: str, inner: str, outcome: Exit
) -> None:
    ws = setup(monkeypatch, spot=True)
    ws.push(
        ack(CONTEXT, '@107'),
        {'channel': channel, 'data': {'coin': '@107', 'ctx': {'coin': inner, 'markPx': '55'}}},
    )
    assert run(CASH + 'market watch-funding-rate', '--symbol @107') == Exit.UNSUPPORTED
    assert (
        run(CASH + 'market watch-mark-price', '--symbol @107 --duration 2 --max-events 1')
        == outcome
    )


def test_perp_book(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    ws = setup(monkeypatch)
    cmd = PERP + 'market watch-order-book --symbol BTC'
    assert run(cmd, '--limit 5') == Exit.UNSUPPORTED
    assert json.loads(capsys.readouterr().out)['status'] == 'not_sent'
    assert not ws.opened
    ws.push(
        ack('l2Book', 'BTC', nSigFigs=None, mantissa=None, fast=False),
        {'channel': 'l2Book', 'data': BOOK | {'coin': 'BTC'}},
    )
    assert run(cmd, '--max-events 1 --duration 2') == 0
    item = json.loads(capsys.readouterr().out.splitlines()[0])
    assert item['limit'] == 20
    assert item['sequence'] is None
    assert item['assetId'] == 0


def test_spot_book_view(monkeypatch: pytest.MonkeyPatch) -> None:
    ws = setup(monkeypatch, spot=True)

    async def check() -> None:
        async with create_exchange('hyperliquid', product='spot') as ex:
            stamp = time.time_ns() // 1_000_000
            ws.push(
                ack('l2Book', '@107'),
                *(
                    {'channel': 'l2Book', 'data': BOOK | {'time': stamp + offset}}
                    for offset in (-5000, -7000, 0)
                ),
            )
            feed = ex.market.watch_order_book(symbol='@107', follow=True)
            assert (await anext(feed))['timestamp'] == stamp - 5000
            assert ex.pool is not None
            assert not ex.pool.views.status(ex.pool)[0]['reusable']
            assert (await anext(feed))['timestamp'] == stamp
            assert (await ws.request()) == {
                'method': 'subscribe',
                'subscription': {'type': 'l2Book', 'coin': '@107'},
            }
            view = (await ex.market.get_order_book(symbol='@107', limit=20)).final
            assert view['transport'] == 'ws'
            assert view['assetId'] == 10107
            assert view['timestamp'] == stamp
            await feed.aclose()

    asyncio.run(check())


def test_reject_rounded_book(monkeypatch: pytest.MonkeyPatch) -> None:
    ws = setup(monkeypatch)
    ws.push(ack('l2Book', 'BTC', nSigFigs=3))
    assert run(PERP + 'market watch-order-book --symbol BTC', '--duration 1') == Exit.FAILED


OPEN = TS // 60_000 * 60_000
BAR: Row = {
    't': OPEN,
    'T': OPEN + 59_999,
    's': 'BTC',
    'i': '1m',
    'o': '10',
    'h': '12',
    'l': '8',
    'c': '9',
    'v': '20.5',
    'n': 20,
}


@pytest.mark.parametrize(('prefix', 'coin'), [(PERP, 'BTC'), (CASH, '@107')])
def test_candles(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], prefix: str, coin: str
) -> None:
    ws = setup(monkeypatch, spot=prefix == CASH)
    approval = ack('candle', coin, interval='1m')
    bar = BAR | {'s': coin}
    ws.push(
        approval,
        {'channel': 'candle', 'data': bar},
        {'channel': 'candle', 'data': [bar, bar | {'c': '12', 'n': 22}]},
    )
    assert (
        run(
            prefix + 'market watch-candles',
            f'--symbol {coin} --interval 1m --duration 2 --max-events 2',
        )
        == 0
    )
    first, last, result = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert first['data'][0]['closed'] is None
    assert first['data'][0]['closeTime'] == OPEN + 59_999
    assert last['data'][0]['tradeCount'] == 22
    assert result['received'] == 2
    assert ws.sent.get_nowait() == approval['data']


def test_candle_interval(monkeypatch: pytest.MonkeyPatch) -> None:
    ws = setup(monkeypatch)
    cmd = PERP + 'market watch-candles --symbol BTC --duration 2'
    assert run(cmd, '--interval 2m') == Exit.UNSUPPORTED
    assert not ws.opened
    ws.push(ack('candle', 'BTC', interval='1m'))
    assert run(cmd, '--interval 1M') == Exit.FAILED
