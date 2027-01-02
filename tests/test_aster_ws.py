"""Aster V3 combined streams with synthetic product catalogs."""

import asyncio
import json
import time
from typing import TYPE_CHECKING

import pytest

from votli import create_exchange
from votli.core.events import Exit
from votli.exchanges.aster import streams

from tests.fixtures import aster as fx
from tests.fixtures.streams import Script
from tests.helpers import run


if TYPE_CHECKING:
    from votli.core.values import Row

ACK = {'id': 1, 'result': None}
BTC = fx.SYMBOL
ETH = 'ETHUSDT'
USDC = 'BTCUSDC'
USDC_PREFIX = '--venue aster --product usdc_perpetual '
TRADE: Row = {
    'e': 'aggTrade',
    's': BTC,
    'E': fx.TIME,
    'T': fx.TIME - 10,
    'a': 28,
    'p': '1000.25',
    'q': '0.002',
    'f': 70,
    'l': 72,
    'm': True,
}


def setup(monkeypatch: pytest.MonkeyPatch, *, cash: bool = False) -> Script:
    api = fx.connect(monkeypatch, cash=cash)
    btc = fx.product(cash=cash)
    items = [btc, btc | {'symbol': ETH, 'baseAsset': 'ETH'}]
    if not cash:
        items.append(btc | {'symbol': USDC, 'quoteAsset': 'USDC', 'marginAsset': 'USDC'})
    api.reply({'symbols': items})
    ws = Script()
    ws.install(monkeypatch)
    return ws


def packet(channel: str, data: Row, symbol: str = BTC) -> Row:
    return {'stream': symbol.lower() + '@' + channel, 'data': data}


def test_native_group(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    ws = setup(monkeypatch)
    first = packet('aggTrade', TRADE)
    ws.push(first, ACK, first, packet('aggTrade', TRADE | {'s': ETH, 'm': False}, ETH))
    assert (
        run(
            fx.PERP + 'market watch-trades' + fx.ASSET,
            '--symbol ETHUSDT --duration 2 --max-events 2',
        )
        == 0
    )
    a, b, final = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert final['received'] == 2
    assert ws.sent.get_nowait() == {
        'method': 'SUBSCRIBE',
        'id': 1,
        'params': ['btcusdt@aggTrade', 'ethusdt@aggTrade'],
    }
    assert ws.opened == [streams.FUTURES.endpoint]
    assert (a['instId'], b['instId']) == (BTC, ETH)
    assert b['baseUnit'] == 'ETH'
    assert b['data'][0]['takerSide'] == 'buy'
    assert a['data'][0] == {
        'tradeId': '28',
        'firstTradeId': '70',
        'lastTradeId': '72',
        'aggregation': 'aggTrade',
        'price': '1000.25',
        'quantity': '0.002',
        'takerSide': 'sell',
        'timestamp': fx.TIME - 10,
    }


def test_settlement(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    ws = setup(monkeypatch)
    ws.push(ACK, packet('aggTrade', TRADE | {'s': USDC}, USDC))
    assert (
        run(USDC_PREFIX + 'market watch-trades', '--symbol BTCUSDC --duration 2 --max-events 1')
        == 0
    )
    assert json.loads(capsys.readouterr().out.splitlines()[0])['quoteUnit'] == 'USDC'


def test_wrong_product(monkeypatch: pytest.MonkeyPatch) -> None:
    ws = setup(monkeypatch)
    assert run(fx.PERP + 'market watch-trades', '--symbol BTCUSDC') == Exit.UNSUPPORTED
    assert not ws.opened


@pytest.mark.parametrize('change', [{'s': ETH}, {'m': 1}, {'e': 'trade'}, {'f': 77}])
def test_wrong_trade(monkeypatch: pytest.MonkeyPatch, change: Row) -> None:
    ws = setup(monkeypatch)
    ws.push(ACK, packet('aggTrade', TRADE | change))
    assert run(fx.PERP + 'market watch-trades' + fx.ASSET, '--duration 2') == Exit.FAILED


PRINT: Row = {
    'e': 'trade',
    's': BTC,
    'E': fx.TIME,
    'T': fx.TIME - 1,
    't': 71,
    'p': '45.8',
    'q': '2',
    'm': False,
}


def test_spot_print(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    ws = setup(monkeypatch, cash=True)
    ws.push(ACK, packet('trade', PRINT))
    assert run(fx.CASH + 'market watch-trades' + fx.ASSET, '--duration 2 --max-events 1') == 0
    data = json.loads(capsys.readouterr().out.splitlines()[0])['data']
    assert data == [
        {
            'tradeId': '71',
            'price': '45.8',
            'quantity': '2',
            'timestamp': fx.TIME - 1,
            'takerSide': 'buy',
        }
    ]
    assert ws.opened == ['wss://sstream.asterdex.com/stream']
    assert ws.sent.get_nowait()['params'] == ['btcusdt@trade']


def test_spot_reject_aggregate(monkeypatch: pytest.MonkeyPatch) -> None:
    ws = setup(monkeypatch, cash=True)
    ws.push(ACK, packet('trade', TRADE))
    assert run(fx.CASH + 'market watch-trades' + fx.ASSET, '--duration 2') == Exit.FAILED


def mark(stamp: int, *, delay: int = 60000) -> Row:
    return packet(
        'markPrice@1s',
        {
            'e': 'markPriceUpdate',
            'E': stamp,
            's': BTC,
            'p': '51.2',
            'i': '51.5',
            'P': '54',
            'r': '-0.000015',
            'T': stamp + delay,
        },
    )


@pytest.mark.parametrize(
    ('name', 'field', 'value'),
    [
        ('mark-price', 'price', '51.2'),
        ('index-price', 'price', '51.5'),
        ('funding-rate', 'rate', '-0.000015'),
    ],
)
def test_reference(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    name: str,
    field: str,
    value: str,
) -> None:
    ws = setup(monkeypatch)
    ws.push(ACK, mark(fx.TIME), mark(fx.TIME - 50), mark(fx.TIME + 50))
    assert run(fx.PERP + 'market watch-' + name + fx.ASSET, '--duration 2 --max-events 2') == 0
    first, second, final = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert first['data'][0][field] == value
    assert second['data'][0]['timestamp'] == fx.TIME + 50
    assert final['received'] == 2
    assert ws.sent.get_nowait()['params'] == ['btcusdt@markPrice@1s']


def test_funding_view(monkeypatch: pytest.MonkeyPatch) -> None:
    ws = setup(monkeypatch)

    async def check() -> None:
        async with create_exchange('aster') as ex:
            stamp = time.time_ns() // 1_000_000
            ws.push(ACK, mark(stamp - 5000), mark(stamp - 100, delay=-1000), mark(stamp))
            stream = ex.market.watch_funding_rate(symbol=BTC, follow=True)
            assert ex.pool is not None
            for _ in range(2):
                await anext(stream)
                assert not ex.pool.views.status(ex.pool)[0]['reusable']
            await anext(stream)
            result = (await ex.market.get_funding_rate(symbol=BTC)).final
            assert result['transport'] == 'ws'
            await stream.aclose()

    asyncio.run(check())


TICK: Row = {
    's': BTC,
    'e': '24hrTicker',
    'E': fx.TIME + 10,
    'c': '10.1',
    'h': '11',
    'l': '9',
    'o': '10',
    'q': '100',
    'v': '10',
    'O': fx.TIME - 86400000,
    'C': fx.TIME,
}


def test_rolling_view(monkeypatch: pytest.MonkeyPatch) -> None:
    ws = setup(monkeypatch)

    async def check() -> None:
        async with create_exchange('aster') as ex:
            stamp = time.time_ns() // 1_000_000
            ws.push(
                ACK,
                *(
                    packet('ticker', TICK | {'C': stamp + d, 'E': stamp + 1, 'O': stamp - 86400000})
                    for d in (-6000, -6000, -7000, 0)
                ),
            )
            stream = ex.market.watch_ticker(symbol=BTC, follow=True)
            old = await anext(stream)
            assert old['ts'] == stamp - 6000
            assert old['pushedAt'] == stamp + 1
            assert ex.pool is not None
            assert not ex.pool.views.status(ex.pool)[0]['reusable']
            assert (await anext(stream))['ts'] == stamp
            result = (await ex.market.get_ticker(symbol=BTC)).final
            assert result['transport'] == 'ws'
            assert result['last'] == '10.1'
            assert result['quoteVolume'] == '100'
            await stream.aclose()

    asyncio.run(check())


def test_spot_ticker_watch_only(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    ws = setup(monkeypatch, cash=True)
    ws.push(ACK, packet('ticker', TICK))
    assert run(fx.CASH + 'market watch-ticker' + fx.ASSET, '--duration 2 --max-events 1') == 0
    event = json.loads(capsys.readouterr().out.splitlines()[0])
    assert event['last'] == '10.1'
    assert 'bidPrice' not in event
    assert ws.sent.get_nowait()['params'] == ['btcusdt@ticker']
    assert run(fx.CASH + '--transport ws market get-ticker' + fx.ASSET, '') == Exit.UNSUPPORTED


DEPTH: Row = {
    'e': 'depthUpdate',
    'E': fx.TIME,
    'T': fx.TIME - 10,
    's': BTC,
    'U': 4,
    'u': 5,
    'pu': 1,
}
SIDES: Row = {'b': [['2', '3']], 'a': [['4', '1']]}


@pytest.mark.parametrize(('cash', 'limit'), [(True, 5), (False, 10), (False, 20)])
def test_depth(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], *, cash: bool, limit: int
) -> None:
    ws = setup(monkeypatch, cash=cash)
    sides = {'bids': SIDES['b'], 'asks': SIDES['a']} if cash else SIDES
    topic = f'depth{limit}@100ms'
    first = packet(topic, DEPTH | sides)
    ws.push(ACK, first, first, packet(topic, DEPTH | SIDES | {'U': 9, 'u': 10, 'pu': 7}))
    assert (
        run(
            fx.prefix(cash) + 'market watch-order-book' + fx.ASSET,
            f'--limit {limit} --duration 2 --max-events 2',
        )
        == Exit.UNKNOWN
    )
    old, gap, latest, final = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert old['timestamp'] == fx.TIME - 10
    assert old['pushedAt'] == fx.TIME
    assert gap['reason'] == 'sequence'
    assert latest['sequence'] == '10'
    assert final['gaps'] == 1
    assert ws.sent.get_nowait()['params'] == ['btcusdt@' + topic]


def test_depth_reject(monkeypatch: pytest.MonkeyPatch) -> None:
    ws = setup(monkeypatch, cash=True)
    cmd = fx.CASH + 'market watch-order-book' + fx.ASSET
    assert run(cmd, '--limit 50') == Exit.UNSUPPORTED
    assert (
        run(fx.CASH + '--transport ws market get-order-book' + fx.ASSET, '--limit 50')
        == Exit.UNSUPPORTED
    )
    assert not ws.opened
    ws.push(ACK, packet('depth5@100ms', DEPTH | SIDES | {'bids': SIDES['b']}))
    assert run(cmd, '--duration 1') == Exit.FAILED


MONTH = 1798761600000
BAR: Row = {
    'i': '1M',
    's': BTC,
    't': MONTH,
    'T': 1801439999999,
    'o': '5',
    'h': '7',
    'l': '3',
    'c': '6',
    'v': '10',
    'q': '53',
    'x': False,
}


def bar_event(stamp: int, **opts: object) -> Row:
    return packet('kline_1M', {'s': BTC, 'e': 'kline', 'E': stamp, 'k': BAR | opts})


@pytest.mark.parametrize('cash', [False, True])
def test_candles(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], *, cash: bool
) -> None:
    ws = setup(monkeypatch, cash=cash)
    ws.push(
        ACK,
        bar_event(MONTH + 2),
        bar_event(MONTH + 1, c='7'),
        bar_event(MONTH + 3),
        bar_event(MONTH + 4, x=True),
    )
    assert (
        run(
            fx.prefix(cash) + 'market watch-candles' + fx.ASSET,
            '--interval 1M --max-events 2 --duration 2',
        )
        == 0
    )
    first, second, final = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert ws.sent.get_nowait()['params'] == ['btcusdt@kline_1M']
    assert first['data'][0]['closed'] is False
    assert second['data'][0]['closed'] is True
    assert second['data'][0]['quoteVolume'] == '53'
    assert final['received'] == 2


@pytest.mark.parametrize('change', [{'x': 'yes'}, {'T': MONTH + 1}, {'s': ETH}, {'i': '1m'}])
def test_reject_bad_bar(monkeypatch: pytest.MonkeyPatch, change: Row) -> None:
    ws = setup(monkeypatch)
    cmd = fx.PERP + 'market watch-candles' + fx.ASSET
    assert run(cmd, '--interval 2m') == Exit.UNSUPPORTED
    assert not ws.opened
    ws.push(ACK, bar_event(MONTH + 10, **change))
    assert run(cmd, '--interval 1M --duration 2') == Exit.FAILED


FORCED: Row = {
    's': BTC,
    'S': 'SELL',
    'q': '3',
    'z': '2',
    'l': '1',
    'T': fx.TIME,
    'X': 'PARTIALLY_FILLED',
    'p': '15',
    'ap': '16',
}
LIQ: Row = {'e': 'forceOrder', 'E': fx.TIME + 1, 'o': FORCED}
LIQ_CMD = 'market watch-liquidations'


def test_liquidations(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    ws = setup(monkeypatch)
    ws.push(ACK, packet('forceOrder', LIQ))
    assert run(fx.PERP + LIQ_CMD + fx.ASSET, '--symbol ETHUSDT --max-events 1 --duration 2') == 0
    sample = json.loads(capsys.readouterr().out.splitlines()[0])
    assert ws.sent.get_nowait()['params'] == ['btcusdt@forceOrder', 'ethusdt@forceOrder']
    assert sample['nativeScope'] == 'symbols'
    assert sample['sampled'] is True
    assert sample['samplingIntervalMs'] == 1000
    assert sample['quantityUnit'] == 'base'
    order = sample['data'][0]
    assert (order['price'], order['averagePrice']) == ('15', '16')
    assert (order['lastFillQuantity'], order['filledQuantity'], order['quantity']) == (
        '1',
        '2',
        '3',
    )


def test_wrong_liquidation(monkeypatch: pytest.MonkeyPatch) -> None:
    ws = setup(monkeypatch)
    assert run(fx.CASH + LIQ_CMD, fx.ASSET) == Exit.UNSUPPORTED
    assert run(fx.PERP + LIQ_CMD + fx.ASSET, fx.ASSET) == Exit.INVALID_ARGUMENTS
    assert not ws.opened
    ws.push(ACK, packet('forceOrder', LIQ | {'o': FORCED | {'s': ETH}}))
    assert run(fx.PERP + LIQ_CMD + fx.ASSET, '--duration 2') == Exit.FAILED
