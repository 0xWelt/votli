"""Isolated OKX cash user stream with synthetic credentials and intercepted REST."""

import asyncio
import json
from typing import TYPE_CHECKING

import pytest

from votli import create_exchange
from votli.core.errors import RejectedError
from votli.core.events import Exit
from votli.core.rest import one, rows
from votli.exchanges.okx import client as api

from tests.fixtures import spot as fx
from tests.fixtures.private_streams import LOGIN, install
from tests.helpers import FAKES, run
from tests.rest_helpers import Wire


if TYPE_CHECKING:
    from votli.core.values import Row


PAIR = 'ETH-BTC'
ARG = {'channel': 'orders', 'instId': PAIR, 'instType': 'SPOT'}
ACK = {'id': '1', 'event': 'subscribe', 'arg': ARG}
LIVE: Row = {
    'instId': PAIR,
    'instType': 'SPOT',
    'ordId': '45',
    'side': 'buy',
    'tdMode': 'cash',
    'ordType': 'market',
    'tgtCcy': 'quote_ccy',
    'sz': '0.03',
    'accFillSz': '0',
    'state': 'live',
    'uTime': '1780000000000',
}
PART = LIVE | {'state': 'partially_filled', 'accFillSz': '0.4', 'uTime': '1780000000001'}
DONE = PART | {'state': 'filled', 'accFillSz': '1', 'uTime': '1780000000002'}
CMD = fx.prefix('okx') + 'trade watch-orders --symbol ' + PAIR


def test_cash_order_recovery(monkeypatch: pytest.MonkeyPatch) -> None:
    rest = Wire(monkeypatch, 'okx', fx.ORIGINS['okx'])
    rest.reply(fx.okx(LIVE), fx.okx(), fx.okx(DONE))
    ws = install(monkeypatch)
    ws.push(LOGIN)

    async def check() -> None:
        async with create_exchange('okx', product='spot') as ex:
            stream = ex.trade.watch_orders(symbol=PAIR, follow=True)
            start = asyncio.create_task(anext(stream))
            assert (await ws.request())['op'] == 'login'
            assert await ws.request() == {'op': 'subscribe', 'id': '1', 'args': [ARG]}
            assert not rest.calls
            ws.push(ACK, {'arg': ARG, 'data': [LIVE, PART]})
            assert (await start)['type'] == 'snapshot'
            event = await anext(stream)
            assert event['product'] == 'spot'
            item = one(rows(event['data']))
            assert (item['quantityUnit'], item['fillUnit'], item['accFillSz']) == (
                'quote',
                'base',
                '0.4',
            )
            ws.push(OSError(), LOGIN, ACK)
            assert (await anext(stream))['type'] == 'gap'
            snap = await anext(stream)
            assert snap['recovery'] is True
            assert one(rows(snap['data']))['state'] == 'filled'
            await stream.aclose()

    asyncio.run(check())
    assert api.ORDER_HISTORY in rest.calls[-1][1]
    for i, call in enumerate(rest.calls):
        assert call[0] == 'GET'
        assert rest.params(i) == {'instType': ['SPOT'], 'instId': [PAIR], 'limit': ['100']}


def test_cli_cash_scope(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    rest = Wire(monkeypatch, 'okx', fx.ORIGINS['okx'])
    rest.reply(fx.okx())
    ws = install(monkeypatch)
    ws.push(LOGIN, ACK, {'arg': ARG, 'data': [DONE | {'debug': FAKES[1]}]})
    assert run(CMD, '--max-events 1 --duration 3') == 0
    output = capsys.readouterr().out
    assert all(secret not in output for secret in FAKES)
    assert json.loads(output.splitlines()[1])['data'][0]['state'] == 'filled'


@pytest.mark.parametrize(
    'bad',
    [
        {'instId': 'BTC-USDT'},
        {'tdMode': 'cross'},
        {'instType': 'SWAP'},
        {'tgtCcy': ''},
        {'tgtCcy': 'base_ccy'},
        {'state': 'live'},
        {'ordType': ''},
    ],
)
def test_invalid_cash_message(monkeypatch: pytest.MonkeyPatch, bad: dict[str, str]) -> None:
    rest = Wire(monkeypatch, 'okx', fx.ORIGINS['okx'])
    rest.reply(fx.okx())
    ws = install(monkeypatch)
    ws.push(LOGIN, ACK, {'arg': ARG, 'data': [DONE | bad]})
    assert run(CMD, '--duration 2') == 1
    assert ws.closed == 1


FIRST = PART | {'tradeId': '88', 'fillSz': '0.4', 'fillPx': '0.03', 'fillTime': '1780000000001'}
LAST = DONE | {
    'tradeId': '89',
    'fillSz': '0.6',
    'fillPx': '0.03',
    'fillTime': '1780000000002',
    'fee': '-0.01',
    'fillFee': '-0.006',
    'fillFeeCcy': 'ETH',
}


def test_same_cash_order_channel(monkeypatch: pytest.MonkeyPatch) -> None:
    rest = Wire(monkeypatch, 'okx', fx.ORIGINS['okx'])
    rest.reply(fx.okx(), fx.okx(FIRST))
    ws = install(monkeypatch)
    ws.push(LOGIN, ACK)

    async def check() -> None:
        async with create_exchange('okx', product='spot') as ex:
            orders = ex.trade.watch_orders(symbol=PAIR)
            fills = ex.trade.watch_fills(symbol=PAIR)
            assert (await anext(orders))['type'] == 'snapshot'
            assert one(rows((await anext(fills))['data']))['tradeId'] == '88'
            assert (await ws.request())['op'] == 'login'
            assert (await ws.request())['args'] == [ARG]
            assert ws.sent.empty()
            ws.push({'arg': ARG, 'data': [FIRST, FIRST, LAST]})
            await orders.aclose()
            event = await anext(fills)
            item = one(rows(event['data']))
            assert event['type'] == 'fill'
            assert (item['tradeId'], item['sz'], item['quantityUnit']) == ('89', '0.6', 'base')
            assert (item['fee'], item['feeCcy']) == ('-0.006', 'ETH')
            await fills.aclose()

    asyncio.run(check())
    assert ws.closed == 1


def test_missing_fill_recovers_native_only(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    rest = Wire(monkeypatch, 'okx', fx.ORIGINS['okx'])
    rest.reply(fx.okx(), fx.okx(FIRST))
    ws = install(monkeypatch)
    ws.push(LOGIN, ACK, {'arg': ARG, 'data': [LAST]})
    assert (
        run(fx.prefix('okx') + 'trade watch-fills --symbol ' + PAIR, '--duration 2 --max-events 1')
        == Exit.UNKNOWN
    )
    _, gap, recovered, event, final = [
        json.loads(line) for line in capsys.readouterr().out.splitlines()
    ]
    assert gap['reason'] == 'incomplete_fill'
    assert recovered['data'][0]['tradeId'] == '88'
    assert event['data'][0]['tradeId'] == '89'
    assert final['gaps'] == 1
    assert final['error']['nextAction'] == 'inspect_read'
    assert api.FILLS in rest.calls[-1][1]
    assert rest.params() == {
        'instId': [PAIR],
        'ordId': ['45'],
        'instType': ['SPOT'],
        'limit': ['100'],
    }


ALGO = ARG | {'channel': 'orders-algo'}
OCO: Row = {
    'algoId': '55',
    'instId': PAIR,
    'instType': 'SPOT',
    'tdMode': 'cash',
    'ordType': 'oco',
    'side': 'sell',
    'sz': '2',
    'state': 'live',
    'uTime': '1780000000000',
    'tpTriggerPx': '0.04',
    'slTriggerPx': '0.02',
    'tpOrdPx': '-1',
    'slOrdPx': '-1',
}
FIRED = OCO | {
    'state': 'effective',
    'uTime': '1780000000010',
    'ordId': '98',
    'ordIdList': ['98'],
    'subAlgoIdList': ['12'],
}


def test_cash_algo_channel(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    rest = Wire(monkeypatch, 'okx', fx.ORIGINS['okx'])
    rest.reply(fx.okx(OCO))
    ws = install(monkeypatch)
    ws.push(
        LOGIN,
        ACK | {'arg': ALGO},
        {'arg': ALGO, 'data': [OCO, OCO | {'ordType': 'trigger'}, FIRED]},
    )
    cmd = fx.prefix('okx') + 'trade watch-algo-orders --symbol ' + PAIR
    assert run(cmd, '--duration 2') == 0
    baseline, event, final = [json.loads(s) for s in capsys.readouterr().out.splitlines()]
    assert baseline['data'][0]['quantityUnit'] == 'base'
    assert rest.params() == {
        'instId': [PAIR],
        'instType': ['SPOT'],
        'limit': ['100'],
        'ordType': ['conditional,oco'],
    }
    assert ws.opened == ['wss://ws.okx.com/ws/v5/business']
    assert ws.sent.get_nowait()['op'] == 'login'
    assert ws.sent.get_nowait()['args'] == [ALGO]
    item = event['data'][0]
    assert item['state'] == 'effective'
    assert item['ordIdList'] == ['98']
    assert item['subAlgoIdList'] == ['12']
    assert len(item['orderLookups']) == 1
    lookup = item['orderLookups'][0]
    assert '--product spot' in lookup
    assert '--order-id 98' in lookup
    assert PAIR in lookup
    assert final['received'] == 1


@pytest.mark.parametrize(
    ('key', 'value'), [('instId', 'BTC-USDT'), ('tdMode', 'cross'), ('ordId', '123')]
)
def test_reject_unrelated_cash_algo(monkeypatch: pytest.MonkeyPatch, key: str, value: str) -> None:
    rest = Wire(monkeypatch, 'okx', fx.ORIGINS['okx'])
    rest.reply(fx.okx())
    ws = install(monkeypatch)
    ws.push(LOGIN, ACK | {'arg': ALGO}, {'arg': ALGO, 'data': [FIRED | {key: value}]})

    async def check() -> None:
        async with create_exchange('okx', product='spot') as ex:
            events = ex.trade.watch_algo_orders(symbol=PAIR)
            assert (await anext(events))['type'] == 'snapshot'
            with pytest.raises(ValueError, match=r'cash strategy|child order'):
                await anext(events)

    asyncio.run(check())


BALANCE = {'channel': 'account', 'ccy': 'ETH'}
CASH = {'ccy': 'ETH', 'eq': '2', 'cashBal': '2', 'availBal': '1', 'uTime': '1780000000000'}
ZERO = CASH | {'cashBal': '0', 'availBal': '0', 'eq': '0', 'uTime': '1780000000001'}


def test_spot_asset_filter(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    rest = Wire(monkeypatch, 'okx', fx.ORIGINS['okx'])
    rest.reply(fx.okx({'details': [CASH]}))
    ws = install(monkeypatch)
    ws.push(
        LOGIN,
        ACK | {'arg': BALANCE},
        {'arg': BALANCE, 'data': [{'details': [CASH | {'ccy': 'BTC'}]}]},
        {'arg': {'channel': 'account'}, 'data': [{'details': []}]},
        {'arg': {'channel': 'account'}, 'data': [{'details': [ZERO], 'totalEq': '500'}]},
    )
    assert run(fx.prefix('okx') + 'account watch-balance --asset ETH', '--duration 2') == 0
    first, event, final = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert first['data'] == [CASH]
    assert event['data'] == [ZERO]
    assert event['ccy'] == 'ETH'
    assert final['received'] == 1
    assert rest.params() == {'ccy': ['ETH']}
    assert ws.sent.get_nowait()['op'] == 'login'
    assert ws.sent.get_nowait()['args'] == [BALANCE]


@pytest.mark.parametrize('option', ['', '--asset ETH,USDT'])
def test_spot_balance_requires_asset(monkeypatch: pytest.MonkeyPatch, option: str) -> None:
    ws = install(monkeypatch)
    cmd = fx.prefix('okx') + 'account watch-balance'
    with pytest.raises(SystemExit) as invalid:
        run(cmd, option)
    assert invalid.value.code == Exit.INVALID_ARGUMENTS
    assert not ws.opened


def test_spot_balance_ambiguous_push(monkeypatch: pytest.MonkeyPatch) -> None:
    rest = Wire(monkeypatch, 'okx', fx.ORIGINS['okx'])
    rest.reply(fx.okx({'details': []}))
    ws = install(monkeypatch)
    ws.push(LOGIN, ACK | {'arg': BALANCE})

    async def check() -> None:
        async with create_exchange('okx', product='spot') as ex:
            stream = ex.account.watch_balance(asset='ETH')
            assert (await anext(stream))['data'] == []
            ws.push(
                {
                    'arg': {'channel': 'account'},
                    'data': [{'details': [CASH, CASH | {'ccy': 'BTC'}]}],
                }
            )
            with pytest.raises(RejectedError, match='Subscription failed'):
                await anext(stream)

    asyncio.run(check())
