"""Isolated OKX cash user stream with synthetic credentials and intercepted REST."""

import asyncio
import json
from typing import TYPE_CHECKING

import pytest

from votli import create_exchange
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
