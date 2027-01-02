"""Gate V4 USDT public subscriptions with synthetic decimal contracts."""

import asyncio
import json
import time
from typing import TYPE_CHECKING

import pytest

from votli import create_exchange
from votli.cli.capabilities import describe
from votli.core.events import Exit
from votli.core.rest import one, row, rows
from votli.exchanges.gate import streams

from tests.fixtures import gate as fx
from tests.fixtures.streams import Script
from tests.helpers import run
from tests.rest_helpers import Wire


if TYPE_CHECKING:
    from votli.core.values import Row


ETH = fx.SYMBOL
BTC = 'BTC_USDT'
TS = 1789300000000
TRADE: Row = {
    'contract': ETH,
    'size': '-0.35',
    'price': '1550',
    'id': 235,
    'create_time_ms': TS - 100,
}


def setup(monkeypatch: pytest.MonkeyPatch, *symbols: str) -> Script:
    rest = Wire(monkeypatch, 'gate', 'api.gateio.ws')
    rest.reply(*(fx.PRODUCT | {'name': s} for s in symbols or (ETH,)))
    ws = Script()
    ws.install(monkeypatch)
    return ws


def ack(channel: str, *payload: str) -> Row:
    return {
        'id': 1,
        'event': 'subscribe',
        'channel': 'futures.' + channel,
        'payload': list(payload),
        'result': {'status': 'success'},
    }


def packet(channel: str, data: object, event: str = 'update') -> Row:
    return {'channel': 'futures.' + channel, 'event': event, 'time_ms': TS, 'result': data}


def test_decimal_contracts_and_batched_push(monkeypatch: pytest.MonkeyPatch) -> None:
    ws = setup(monkeypatch, BTC, ETH)
    ws.push(
        ack('trades', ETH, BTC),
        packet('trades', [TRADE, TRADE, TRADE | {'contract': BTC, 'size': '4.1'}]),
    )

    async def check() -> None:
        async with create_exchange('gate') as ex:
            stream = ex.market.watch_trades(symbol=(BTC, ETH), follow=True)
            first = await anext(stream)
            assert (first['instId'], first['quantityUnit']) == (ETH, 'contract')
            item = one(rows(first['data']))
            assert (item['quantity'], item['takerSide'], item['timestamp']) == (
                '0.35',
                'sell',
                TS - 100,
            )
            second = await anext(stream)
            assert second['instId'] == BTC
            assert one(rows(second['data']))['takerSide'] == 'buy'
            sent = await ws.request()
            assert sent['payload'] == [BTC, ETH]
            assert sent['channel'] == 'futures.trades'
            assert sent['id'] == 1
            await stream.aclose()

    asyncio.run(check())
    assert ws.opened == ['wss://fx-ws.gateio.ws/v4/ws/usdt']
    assert ws.headers == [{'X-Gate-Size-Decimal': '1'}]


@pytest.mark.parametrize(
    'bad',
    [
        ack('trades', BTC),
        ack('trades', ETH, ETH),
        ack('trades', ETH) | {'result': {'status': 'failed'}},
    ],
)
def test_bad_confirmation(monkeypatch: pytest.MonkeyPatch, bad: Row) -> None:
    ws = setup(monkeypatch)
    ws.push(packet('trades', [TRADE]), bad)
    assert run(fx.PREFIX + 'market watch-trades' + fx.SUFFIX, '--duration 2') == Exit.FAILED


@pytest.mark.parametrize('bad', [{'size': 2}, {'size': '0'}, {'create_time_ms': 1789300000}])
def test_trade_preserves_decimal_protocol(monkeypatch: pytest.MonkeyPatch, bad: Row) -> None:
    ws = setup(monkeypatch)
    ws.push(ack('trades', ETH), packet('trades', [TRADE | bad]))
    assert run(fx.PREFIX + 'market watch-trades' + fx.SUFFIX, '--duration 2') == Exit.FAILED


TICK: Row = fx.TICKER | {
    'index_price': '1998.5',
    't': TS,
    'funding_rate': '0.0002',
    'funding_rate_indicative': '0.5',
    'funding_next_apply': 1789301000,
}


def test_gate_ticker_and_native_prices(monkeypatch: pytest.MonkeyPatch) -> None:
    ws = setup(monkeypatch, *[ETH] * 4)

    async def check() -> None:
        async with create_exchange('gate') as ex:
            watches = [
                f(symbol=ETH, follow=True)
                for f in (
                    ex.market.watch_ticker,
                    ex.market.watch_mark_price,
                    ex.market.watch_index_price,
                    ex.market.watch_funding_rate,
                )
            ]
            ws.push(
                ack('tickers', ETH), packet('tickers', [TICK | {'t': time.time_ns() // 1_000_000}])
            )
            result = await asyncio.wait_for(asyncio.gather(*(anext(s) for s in watches)), 3)
            tick, mark, index, rate = [one(rows(event['data'])) for event in result]
            assert tick['lastPrice'] == '2000'
            assert (mark['price'], index['price']) == ('2001', '1998.5')
            assert (rate['rate'], rate['nextFundingTime']) == ('0.0002', 1789301000000)
            assert (await ws.request())['channel'] == 'futures.tickers'
            assert ws.sent.empty()
            assert (await ex.market.get_index_price(symbol=ETH)).final['transport'] == 'ws'
            assert (await ex.market.get_mark_price(symbol=ETH)).final['transport'] == 'ws'
            for stream in watches:
                await stream.aclose()

    asyncio.run(check())
    assert run(fx.PREFIX + '--transport ws market get-ticker' + fx.SUFFIX, '') == Exit.UNSUPPORTED


def test_no_funding_schedule_from_clock(monkeypatch: pytest.MonkeyPatch) -> None:
    ws = setup(monkeypatch)
    ws.push(ack('tickers', ETH), packet('tickers', [TICK | {'funding_next_apply': None}]))
    assert (
        run(fx.PREFIX + 'market watch-funding-rate' + fx.SUFFIX, '--duration 2') == Exit.UNSUPPORTED
    )


BOOK: Row = {
    't': TS,
    's': 'ob.ETH_USDT.400',
    'full': True,
    'u': 200,
    'b': [['11', '1.5']],
    'a': [['12', '2']],
}


def test_gate_book_before_ack_and_incremental(monkeypatch: pytest.MonkeyPatch) -> None:
    ws = setup(monkeypatch)
    topic = 'ob.ETH_USDT.400'
    change = {'t': TS + 1, 's': topic, 'U': 201, 'u': 215, 'b': [['11', '0'], ['10', '0.1']]}
    ws.push(packet('obu', BOOK), ack('obu', topic), packet('obu', change))

    async def check() -> None:
        async with create_exchange('gate') as ex:
            cmds = row(row(describe(type(ex))['commands'])['market'])
            assert row(cmds['watch-order-book'])['wsDepths'] == [50, 400]
            assert row(cmds['get-order-book'])['wsDepths'] == [50]
            stream = ex.market.watch_order_book(symbol=ETH, limit=400, follow=True)
            assert (await anext(stream))['sequence'] == '200'
            updated = await anext(stream)
            assert updated['bids'] == [{'price': '10', 'quantity': '0.1'}]
            assert updated['asks'] == [{'price': '12', 'quantity': '2'}]
            assert (await ws.request())['payload'] == [topic]
            await stream.aclose()

    asyncio.run(check())
    assert run(fx.PREFIX + 'market watch-order-book' + fx.SUFFIX, '--limit 20') == Exit.UNSUPPORTED
    assert run(fx.PREFIX + 'market get-order-book' + fx.SUFFIX, '--limit 400') == Exit.UNSUPPORTED


def test_obu_gap_and_reset() -> None:
    snapshot = streams.depth(None, BOOK)
    delta = {'t': TS + 1, 's': BOOK['s'], 'U': 202, 'u': 215, 'a': [['12', '0.7']]}
    with pytest.raises(ValueError, match='Missing Gate updates'):
        streams.depth(snapshot, delta)
    reset = streams.depth(snapshot, BOOK | {'u': 1})
    assert reset
    assert reset['sequence'] == 1
    assert streams.depth(snapshot, delta | {'U': 199, 'u': 200}) is None


BAR: Row = {
    't': 1789300000,
    'n': '10s_ETH_USDT',
    'o': '10',
    'h': '12',
    'l': '9',
    'c': '11',
    'v': '1.25',
    'a': '13.3',
}


def test_gate_candles_preserve_optional_finality(monkeypatch: pytest.MonkeyPatch) -> None:
    ws = setup(monkeypatch)
    cmd = fx.PREFIX + 'market watch-candles' + fx.SUFFIX
    assert run(cmd, '--symbol BTC_USDT') == Exit.UNSUPPORTED
    assert run(cmd, '--interval 1w') == Exit.UNSUPPORTED
    assert not ws.opened
    ws.push(ack('candlesticks', '10s', ETH), packet('candlesticks', [BAR, BAR | {'w': True}]))

    async def check() -> None:
        async with create_exchange('gate') as ex:
            table = row(row(describe(type(ex))['commands'])['market'])
            assert row(table['watch-candles'])['maxSymbols'] == 1
            assert row(table['watch-trades'])['maxSymbols'] == 32
            stream = ex.market.watch_candles(symbol=ETH, interval='10s', follow=True)
            first = await anext(stream)
            candle = one(rows(first['data']))
            assert (first['quantityUnit'], candle['openTime'], candle['closed']) == (
                'contract',
                TS,
                None,
            )
            assert (candle['volume'], candle['quoteVolume']) == ('1.25', '13.3')
            assert one(rows((await anext(stream))['data']))['closed'] is True
            assert (await ws.request())['payload'] == ['10s', ETH]
            await stream.aclose()

    asyncio.run(check())


def test_bad_gate_candle_confirmation() -> None:
    with pytest.raises(ValueError, match='confirmation'):
        streams.bar(BAR | {'w': 'true'})


STAT: Row = {
    'time': 1789300000,
    'contract': ETH,
    'open_interest': '70.3',
    'open_interest_usd': 400.25,
}


def test_gate_interest_uses_stats_timestamp(monkeypatch: pytest.MonkeyPatch) -> None:
    ws = setup(monkeypatch)

    async def check() -> None:
        async with create_exchange('gate') as ex:
            # Live pushes can carry one object. The documented examples also use a list.
            stamp = int(time.time())
            stale = STAT | {'time': stamp - 330}
            fresh = STAT | {'time': stamp, 'open_interest': '71.4'}
            ws.push(
                ack('contract_stats', ETH, '5m'),
                packet('contract_stats', stale) | {'time_ms': stamp * 1000},
                packet('contract_stats', [stale, fresh]) | {'time_ms': stamp * 1000},
            )
            stream = ex.market.watch_open_interest(symbol=ETH, follow=True)
            report = await anext(stream)
            first = one(rows(report['data']))
            assert (first['openInterest'], first['interval'], first['timestamp']) == (
                '70.3',
                '5m',
                (stamp - 330) * 1000,
            )
            assert first['quoteValue'] == '400.25'
            assert report['pushedAt'] == stamp * 1000
            assert (await ws.request())['payload'] == [ETH, '5m']
            assert ex.pool is not None
            assert not ex.pool.views.status(ex.pool)[0]['reusable']
            assert one(rows((await anext(stream))['data']))['openInterest'] == '71.4'
            assert (await ex.market.get_open_interest(symbol=ETH)).final['transport'] == 'ws'
            await stream.aclose()

    asyncio.run(check())


def test_gate_reject_other_stats_interval(monkeypatch: pytest.MonkeyPatch) -> None:
    ws = setup(monkeypatch)
    ws.push(ack('contract_stats', ETH, '1m'), packet('contract_stats', [STAT]))
    assert run(fx.PREFIX + 'market watch-open-interest' + fx.SUFFIX, '--duration 2') == Exit.FAILED


LIQ: Row = {'contract': ETH, 'time': TS - 150, 'price': '12.4', 'size': '-0.5'}
LQ = 'public_liquidates'


def test_gate_native_liquidation_group(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    ws = setup(monkeypatch, ETH, BTC)
    ws.push(ack(LQ, ETH, BTC), packet(LQ, [LIQ, LIQ | {'price': 12.2, 'size': '1.3'}]))
    cmd = fx.PREFIX + 'market watch-liquidations' + fx.SUFFIX
    assert run(cmd, '--symbol BTC_USDT --duration 3 --max-events 1') == 0
    event, final = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert event['nativeScope'] == 'symbols'
    assert event['quantityUnit'] == 'contract'
    assert final['received'] == 1
    first, second = event['data']
    assert first['signedQuantity'] == '-0.5'
    assert second['price'] == '12.2'
    assert 'positionSide' not in first
    assert ws.sent.get_nowait()['payload'] == [ETH, BTC]


def test_gate_liquidation_scope(monkeypatch: pytest.MonkeyPatch) -> None:
    ws = setup(monkeypatch)
    ws.push(ack(LQ, ETH), packet(LQ, [LIQ, LIQ | {'contract': BTC}]))
    cmd = fx.PREFIX + 'market watch-liquidations' + fx.SUFFIX
    assert run(cmd, fx.SUFFIX) == Exit.INVALID_ARGUMENTS
    assert not ws.opened
    assert run(cmd, '--duration 2') == Exit.FAILED
