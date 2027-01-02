"""Native Spot WS API messages, entirely synthetic credentials and transport."""

import asyncio
import hmac
import json
from typing import TYPE_CHECKING

import pytest

from votli import create_exchange
from votli.auth import profiles
from votli.core.errors import RejectedError
from votli.core.events import Exit
from votli.core.rest import one, rows
from votli.exchanges.binance import client as api
from votli.exchanges.binance import spot_streams as user

from tests.fixtures import spot as fx
from tests.fixtures.private_streams import install
from tests.helpers import FAKES, run
from tests.rest_helpers import Wire


if TYPE_CHECKING:
    from votli.core.values import Row

    from tests.fixtures.streams import Script


SYMBOL = 'BTCUSDT'
ACK = {'id': '1', 'status': 200, 'result': {'subscriptionId': 0}}
OPEN: Row = {
    'symbol': SYMBOL,
    'orderId': 45,
    'clientOrderId': 'one',
    'status': 'NEW',
    'side': 'BUY',
    'type': 'LIMIT',
    'origQty': '2',
    'executedQty': '0',
    'price': '50',
    'updateTime': 1780000000000,
}
PART: Row = {
    'e': 'executionReport',
    's': SYMBOL,
    'i': 45,
    'c': 'one',
    'S': 'BUY',
    'o': 'LIMIT',
    'T': 1780000000001,
    'E': 1780000000001,
    'q': '2',
    'z': '1',
    'p': '50',
    'Q': '0',
    'X': 'PARTIALLY_FILLED',
    'x': 'TRADE',
}
CANCEL = PART | {'c': 'cancel', 'C': 'one', 'T': 1780000000002, 'X': 'CANCELED', 'x': 'CANCELED'}


def setup(monkeypatch: pytest.MonkeyPatch) -> tuple[Wire, Script]:
    rest = Wire(monkeypatch, 'binance', fx.ORIGINS['binance'])
    ws = install(monkeypatch)
    monkeypatch.setattr(
        profiles, 'selected', lambda venue: FAKES[:2] if venue == 'binance' else None
    )
    return rest, ws


def frame(data: Row) -> Row:
    return {'subscriptionId': 0, 'event': data}


def test_binance_signed_order_filter(monkeypatch: pytest.MonkeyPatch) -> None:
    rest, ws = setup(monkeypatch)
    rest.reply([OPEN])

    async def check() -> None:
        async with create_exchange('binance', product='spot') as ex:
            stream = ex.trade.watch_orders(symbol=SYMBOL, follow=True)
            start = asyncio.create_task(anext(stream))
            packet = await ws.request()
            assert packet['method'] == 'userDataStream.subscribe.signature'
            assert packet['id'] == '1'
            params = packet['params']
            expected = '{"e":["executionReport"],"s":["BTCUSDT"]}'
            assert params['filter'] == json.loads(expected)
            assert params['apiKey'] == FAKES[0]
            message = f'apiKey={FAKES[0]}&filter={expected}&timestamp={params["timestamp"]}'
            assert (
                params['signature']
                == hmac.digest(FAKES[1].encode(), message.encode(), 'sha256').hex()
            )
            assert not rest.calls
            ws.push(ACK)
            snapshot = await start
            assert snapshot['source'] == 'rest'
            ws.push(frame(PART), frame(PART), frame(CANCEL))
            event = await anext(stream)
            assert one(rows(event['data']))['state'] == 'partially_filled'
            canceled = one(rows((await anext(stream))['data']))
            assert canceled['clOrdId'] == 'one'
            assert canceled['state'] == 'canceled'
            assert ex.pool is not None
            other = user.Identity(api.BinanceAuth('other', 'other'))
            with pytest.raises(ValueError, match='identity'):
                ex.pool.scoped_feed(user.USER, other, 'executionReport:ETHBTC')
            await stream.aclose()

    asyncio.run(check())
    assert ws.opened == [user.ENDPOINT]
    assert ws.closed == 1
    assert rest.params()['symbol'] == [SYMBOL]
    assert '/api/v3/openOrders?' in rest.calls[0][1]


def test_binance_spot_cli_units(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    rest, ws = setup(monkeypatch)
    rest.reply([])
    ws.push(ACK, frame(PART | {'o': 'MARKET', 'Q': '0.5', 'q': '0', 'debug': 'omit-me'}))
    assert (
        run(
            fx.prefix('binance') + 'trade watch-orders --symbol ' + SYMBOL,
            '--max-events 1 --duration 2',
        )
        == 0
    )
    output = capsys.readouterr().out
    assert all(secret not in output for secret in FAKES)
    assert 'omit-me' not in output
    first, event, final = [json.loads(s) for s in output.splitlines()]
    assert first['data'] == []
    item = event['data'][0]
    assert (item['sz'], item['quantityUnit'], item['fillUnit']) == ('0.5', 'quote', 'base')
    assert final['received'] == 1


def test_binance_spot_recovery(monkeypatch: pytest.MonkeyPatch) -> None:
    rest, ws = setup(monkeypatch)
    rest.reply(
        [OPEN], [], [OPEN | {'status': 'FILLED', 'executedQty': '2', 'updateTime': 1780000000022}]
    )
    ws.push(ACK)

    async def check() -> None:
        async with create_exchange('binance', product='spot') as ex:
            stream = ex.trade.watch_orders(symbol=SYMBOL, follow=True)
            assert (await anext(stream))['type'] == 'snapshot'
            ws.push(frame({'e': 'eventStreamTerminated'}), ACK)
            assert (await anext(stream))['type'] == 'gap'
            snap = await anext(stream)
            assert snap['recovery'] is True
            assert one(rows(snap['data']))['state'] == 'filled'
            await stream.aclose()

    asyncio.run(check())
    assert ws.closed == 2
    assert '/api/v3/allOrders?' in rest.calls[-1][1]
    assert all(c[0] == 'GET' for c in rest.calls)
    assert rest.params()['symbol'] == [SYMBOL]


@pytest.mark.parametrize(
    'bad',
    [
        frame(PART | {'s': 'ETHBTC'}),
        frame(PART) | {'subscriptionId': False},
        frame(PART) | {'subscriptionId': 7},
        frame(PART | {'e': 'listStatus'}),
        frame(PART | {'c': FAKES[1]}),
    ],
)
def test_wrong_user_event(monkeypatch: pytest.MonkeyPatch, bad: Row) -> None:
    rest, ws = setup(monkeypatch)
    rest.reply([])
    ws.push(ACK)

    async def check() -> None:
        async with create_exchange('binance', product='spot') as ex:
            stream = ex.trade.watch_orders(symbol=SYMBOL)
            assert (await anext(stream))['type'] == 'snapshot'
            ws.push(bad)
            with pytest.raises(RejectedError, match='Subscription failed'):
                await anext(stream)

    asyncio.run(check())


def test_subscription_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    rest, ws = setup(monkeypatch)
    ws.push({'id': '1', 'status': 400, 'error': {'code': -1022}})
    assert (
        run(fx.prefix('binance') + 'trade watch-orders --symbol ' + SYMBOL, '--duration 2')
        == Exit.FAILED
    )
    assert not rest.calls


def test_scoped_socket_reuse_and_isolation(monkeypatch: pytest.MonkeyPatch) -> None:
    setup(monkeypatch)
    identity = user.Identity(api.BinanceAuth(*FAKES[:2]))

    async def check() -> None:
        async with create_exchange('binance', product='spot') as ex:
            assert ex.pool is not None
            pool = ex.pool
            first = pool.scoped_feed(user.USER, identity, 'executionReport:BTCUSDT')
            async with first.listen('executionReport:BTCUSDT'):
                assert pool.scoped_feed(user.USER, identity, 'executionReport:BTCUSDT') is first
                assert pool.scoped_feed(user.USER, identity, 'executionReport:ETHBTC') is not first
                assert SYMBOL not in str(first.status())
        async with create_exchange('binance') as future:
            assert future.pool is not None
            with pytest.raises(ValueError, match='origin'):
                future.pool.scoped_feed(user.USER, identity, 'executionReport:BTCUSDT')

    asyncio.run(check())


def test_interrupted_snapshot_does_not_advance_order(monkeypatch: pytest.MonkeyPatch) -> None:
    _, ws = setup(monkeypatch)
    ws.push(ACK)
    entered = asyncio.Event()
    resume = asyncio.Event()
    calls = 0

    async def snapshot(
        _self: user.Orders, _auth: api.BinanceAuth, recovery: bool
    ) -> tuple[list[Row], bool]:
        nonlocal calls
        calls += 1
        if not recovery:
            entered.set()
            await resume.wait()
        return [OPEN], False

    monkeypatch.setattr(user.Orders, 'snapshot', snapshot)

    async def check() -> None:
        async with create_exchange('binance', product='spot') as ex:
            stream = ex.trade.watch_orders(symbol=SYMBOL, duration=5)
            task = asyncio.create_task(anext(stream))
            await asyncio.wait_for(entered.wait(), 2)
            ws.push(OSError('disconnect'), ACK)
            await ws.request()
            await asyncio.wait_for(ws.request(), 3)
            resume.set()
            assert (await task)['type'] == 'gap'
            event = await anext(stream)
            assert event['recovery'] is True
            assert one(rows(event['data']))['ordId'] == '45'
            assert calls == 2
            await stream.aclose()

    asyncio.run(check())


FILL: Row = {
    'symbol': SYMBOL,
    'orderId': 45,
    'id': 70,
    'price': '50',
    'qty': '1',
    'quoteQty': '50',
    'commission': '0.01',
    'commissionAsset': 'BNB',
    'time': 1780000000001,
    'isBuyer': True,
}
FIRST = PART | {'t': 70, 'l': '1', 'L': '50', 'Y': '50', 'n': '0.01', 'N': 'BNB'}
SECOND = FIRST | {'t': 71, 'X': 'FILLED', 'z': '2', 'T': 1780000000002}


def test_fills_share_execution_reports(monkeypatch: pytest.MonkeyPatch) -> None:
    rest, ws = setup(monkeypatch)
    rest.reply([], [FILL])
    ws.push(ACK)

    async def check() -> None:
        async with create_exchange('binance', product='spot') as ex:
            orders = ex.trade.watch_orders(symbol=SYMBOL)
            fills = ex.trade.watch_fills(symbol=SYMBOL)
            assert (await anext(orders))['type'] == 'snapshot'
            assert one(rows((await anext(fills))['data']))['tradeId'] == '70'
            assert (await ws.request())['params']['filter'] == {
                'e': ['executionReport'],
                's': [SYMBOL],
            }
            assert ws.sent.empty()
            ws.push(
                frame(FIRST),
                frame(SECOND | {'x': 'TRADE_PREVENTION', 't': -1}),
                frame(CANCEL),
                frame(SECOND),
            )
            await orders.aclose()
            event = await anext(fills)
            item = one(rows(event['data']))
            assert (item['tradeId'], item['sz'], item['fillTime']) == ('71', '1', 1780000000002)
            assert (item['commission'], item['commissionAsset']) == ('0.01', 'BNB')
            await fills.aclose()

    asyncio.run(check())
    assert ws.opened == [user.ENDPOINT]
    assert '/api/v3/myTrades?' in rest.calls[-1][1]


def test_fills_reconnect_uses_inclusive_cursor(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(user.Fills, 'page_size', 2)
    rest, ws = setup(monkeypatch)
    rest.reply([FILL], [FILL, FILL | {'id': 71}], [FILL | {'id': 72}])
    ws.push(ACK)

    async def check() -> None:
        async with create_exchange('binance', product='spot') as ex:
            stream = ex.trade.watch_fills(symbol=SYMBOL, follow=True)
            assert (await anext(stream))['type'] == 'snapshot'
            ws.push(OSError(), ACK)
            assert (await anext(stream))['type'] == 'gap'
            event = await anext(stream)
            assert [trade['tradeId'] for trade in rows(event['data'])] == ['71', '72']
            assert event['possiblyTruncated'] is False
            await stream.aclose()

    asyncio.run(check())
    assert rest.params(1)['fromId'] == ['70']
    assert rest.params(2)['fromId'] == ['72']


@pytest.mark.parametrize('bad', [{'l': '0'}, {'l': '3'}, {'t': -1}, {'L': '0'}, {'S': 'UNKNOWN'}])
def test_cli_refuses_bad_fill(monkeypatch: pytest.MonkeyPatch, bad: Row) -> None:
    rest, ws = setup(monkeypatch)
    rest.reply([])
    ws.push(ACK, frame(SECOND | bad))
    assert (
        run(fx.prefix('binance') + 'trade watch-fills --symbol ' + SYMBOL, '--duration 2')
        == Exit.FAILED
    )
    assert len(rest.calls) == 1


LIST: Row = {
    'symbol': SYMBOL,
    'orderListId': 0,
    'contingencyType': 'OCO',
    'listStatusType': 'EXEC_STARTED',
    'listOrderStatus': 'EXECUTING',
    'listClientOrderId': 'pair',
    'transactionTime': 1780000000000,
    'orders': [
        {'symbol': SYMBOL, 'orderId': 1, 'clientOrderId': 'a'},
        {'symbol': SYMBOL, 'orderId': 2, 'clientOrderId': 'b'},
    ],
}
STATUS: Row = {
    'e': 'listStatus',
    's': SYMBOL,
    'g': 0,
    'c': 'OCO',
    'l': 'ALL_DONE',
    'L': 'ALL_DONE',
    'C': 'pair',
    'T': 1780000000001,
    'O': [{'s': SYMBOL, 'i': 1, 'c': 'a'}, {'s': SYMBOL, 'i': 2, 'c': 'b'}],
}


def test_list_event_preserves_native_members(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    rest, ws = setup(monkeypatch)
    rest.reply([LIST, LIST | {'symbol': 'ETHUSDT', 'orderListId': 20}])
    ws.push(ACK, frame(STATUS))
    assert (
        run(fx.prefix('binance') + 'trade watch-algo-orders --symbol ' + SYMBOL, '--duration 2')
        == 0
    )
    first, event, final = [json.loads(s) for s in capsys.readouterr().out.splitlines()]
    assert len(first['data']) == 1
    assert first['data'][0]['state'] == 'live'
    assert ws.sent.get_nowait()['params']['filter'] == {'e': ['listStatus'], 's': [SYMBOL]}
    item = event['data'][0]
    assert item['algoId'] == '0'
    assert item['state'] == 'finished'
    assert item['orders'] == [{'ordId': '1', 'clOrdId': 'a'}, {'ordId': '2', 'clOrdId': 'b'}]
    assert final['received'] == 1


def test_list_recovery_scopes_account_window(monkeypatch: pytest.MonkeyPatch) -> None:
    rest, ws = setup(monkeypatch)
    done = LIST | {
        'listStatusType': 'ALL_DONE',
        'listOrderStatus': 'ALL_DONE',
        'transactionTime': 1780000000001,
    }
    other = LIST | {'symbol': 'ETHBTC'}
    rest.reply([LIST], [], [done] + [other] * 999)
    ws.push(ACK)

    async def check() -> None:
        async with create_exchange('binance', product='spot') as ex:
            stream = ex.trade.watch_algo_orders(symbol=SYMBOL, follow=True)
            assert (await anext(stream))['type'] == 'snapshot'
            ws.push(OSError(), ACK)
            assert (await anext(stream))['type'] == 'gap'
            snap = await anext(stream)
            assert snap['possiblyTruncated'] is True
            assert one(rows(snap['data']))['state'] == 'finished'
            await stream.aclose()

    asyncio.run(check())
    assert '/api/v3/allOrderList?' in rest.calls[-1][1]


def test_foreign_list_member() -> None:
    with pytest.raises(ValueError, match='symbol mismatch'):
        user.Lists(SYMBOL).accept(STATUS | {'O': [{'s': 'ETHBTC'}]})


ACCOUNT: Row = {
    'accountType': 'SPOT',
    'updateTime': 1780000000000,
    'balances': [
        {'asset': 'ETH', 'free': '2', 'locked': '3'},
        {'asset': 'BTC', 'free': '99', 'locked': '8'},
    ],
}
ZERO: Row = {'a': 'ETH', 'f': '0', 'l': '0'}
BALANCE: Row = {'e': 'outboundAccountPosition', 'u': 1780000000001, 'B': [ZERO]}


def test_cash_balance_filters_only_native_entries(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    rest, ws = setup(monkeypatch)
    rest.reply(ACCOUNT)
    other = {'a': 'BTC', 'f': '21', 'l': '2'}
    ws.push(ACK, frame(BALANCE | {'B': [other]}), frame(BALANCE | {'B': [other, ZERO]}))
    assert run(fx.prefix('binance') + 'account watch-balance --asset ETH', '--duration 2') == 0
    first, event, final = [json.loads(s) for s in capsys.readouterr().out.splitlines()]
    assert first['data'] == [
        {'asset': 'ETH', 'free': '2', 'locked': '3', 'updateTime': 1780000000000}
    ]
    assert event['data'] == [
        {'asset': 'ETH', 'free': '0', 'locked': '0', 'updateTime': 1780000000001}
    ]
    assert final['received'] == 1
    assert ws.sent.get_nowait()['params']['filter'] == {'e': ['outboundAccountPosition']}
    assert rest.params()['omitZeroBalances'] == ['false']


def test_two_assets_one_account_subscription(monkeypatch: pytest.MonkeyPatch) -> None:
    rest, ws = setup(monkeypatch)
    rest.reply(ACCOUNT, ACCOUNT)
    ws.push(ACK)

    async def check() -> None:
        async with create_exchange('binance', product='spot') as ex:
            eth = ex.account.watch_balance(asset='ETH')
            btc = ex.account.watch_balance(asset='BTC')
            assert (await anext(eth))['ccy'] == 'ETH'
            assert (await anext(btc))['ccy'] == 'BTC'
            ws.push(frame(BALANCE | {'B': [ZERO, {'a': 'BTC', 'f': '9', 'l': '5'}]}))
            assert one(rows((await anext(eth))['data']))['free'] == '0'
            assert one(rows((await anext(btc))['data']))['free'] == '9'
            assert (await ws.request())['method'] == 'userDataStream.subscribe.signature'
            assert ws.sent.empty()
            await btc.aclose()
            await eth.aclose()

    asyncio.run(check())
    assert ws.opened == [user.ENDPOINT]


@pytest.mark.parametrize(
    'bad', [BALANCE | {'B': [ZERO, ZERO]}, BALANCE | {'B': [{'a': 'ETH', 'f': '8'}]}]
)
def test_bad_balance(monkeypatch: pytest.MonkeyPatch, bad: Row) -> None:
    rest, ws = setup(monkeypatch)
    rest.reply(ACCOUNT | {'balances': []})
    ws.push(ACK, frame(bad))
    assert (
        run(fx.prefix('binance') + 'account watch-balance --asset ETH', '--duration 2')
        == Exit.FAILED
    )
