import asyncio
import json
from typing import TYPE_CHECKING

import pytest

from votli import OKX
from votli.exchanges.okx import client as api
from votli.exchanges.okx.private import AlgoOrders

from tests.fixtures.private_streams import ACK, ARG, LOGIN, install
from tests.helpers import ID, reply, run


if TYPE_CHECKING:
    from unittest.mock import Mock


TOPIC = ARG | {'channel': 'orders-algo'}
SUBSCRIBED = ACK | {'arg': TOPIC}
PROTECTION = {
    'algoId': '1234',
    'algoClOrdId': 'leg9',
    'state': 'live',
    'instId': ID,
    'instType': 'SWAP',
    'ordType': 'oco',
    'uTime': '1780000000000',
    'side': 'sell',
    'posSide': 'long',
    'sz': '1',
    'tpTriggerPx': '105',
    'slTriggerPx': '90',
    'reduceOnly': 'true',
}
DONE = PROTECTION | {
    'state': 'effective',
    'ordId': '987',
    'ordIdList': ['987'],
    'uTime': '1780000000010',
}


def test_business_stream(
    monkeypatch: pytest.MonkeyPatch, wire: Mock, capsys: pytest.CaptureFixture[str]
) -> None:
    ws = install(monkeypatch)
    wire.http.getresponse.side_effect = [reply(PROTECTION), reply()]
    ws.push(LOGIN, SUBSCRIBED, {'arg': TOPIC, 'data': [PROTECTION, DONE]})
    assert run('trade watch-algo-orders --symbol ' + ID, '') == 0
    first, event, last = [json.loads(s) for s in capsys.readouterr().out.splitlines()]
    assert ws.opened == ['wss://ws.okx.com/ws/v5/business']
    assert ws.sent.get_nowait()['op'] == 'login'
    assert ws.sent.get_nowait()['args'] == [TOPIC]
    assert first['data'][0]['algoClOrdId'] == 'leg9'
    assert event['type'] == 'algo_order'
    actual = event['data'][0]
    assert actual['algoId'] == '1234'
    assert actual['ordIdList'] == ['987']
    assert 'get-order' in actual['orderLookups'][0]
    assert last['received'] == 1
    paths = [r.args[1] for r in wire.http.request.call_args_list]
    assert len(paths) == 2
    assert 'ordType=conditional%2Coco' in paths[0]
    assert 'ordType=trigger' in paths[1]


def test_strategy_recovery(monkeypatch: pytest.MonkeyPatch, wire: Mock) -> None:
    ws = install(monkeypatch)
    wire.http.getresponse.side_effect = [
        reply(PROTECTION),
        reply(),
        reply(),
        reply(DONE),
        *[reply() for _ in range(6)],
    ]

    async def check() -> None:
        async with OKX() as ex:
            stream = ex.trade.watch_algo_orders(symbol=ID)
            ws.push(LOGIN, SUBSCRIBED)
            assert (await anext(stream))['type'] == 'snapshot'
            ws.push(OSError('disconnect'), LOGIN, SUBSCRIBED)
            assert (await anext(stream))['type'] == 'gap'
            baseline = await anext(stream)
            assert baseline['recovery'] is True
            assert 'effective' in str(baseline['data'])
            trigger = PROTECTION | {'ordType': 'trigger', 'algoId': '456'}
            ws.push({'arg': TOPIC, 'data': [PROTECTION, trigger]})
            assert '456' in str((await anext(stream))['data'])
            await stream.aclose()

    asyncio.run(check())
    assert sum(api.ALGO_HISTORY in r.args[1] for r in wire.http.request.call_args_list) == 6
    assert all(r.args[0] == 'GET' for r in wire.http.request.call_args_list)


@pytest.mark.parametrize(
    'change',
    [
        {'ordType': 'move_order_stop'},
        {'instType': 'SPOT'},
        {'instId': 'BTC-USDT-SWAP'},
        {'state': 'invalid'},
        {'ordIdList': ['11'], 'ordId': '12'},
        {'uTime': ''},
    ],
)
def test_reject_invalid_strategy(change: dict[str, str]) -> None:
    with pytest.raises(ValueError, match=r'.+'):
        AlgoOrders(ID).accept({**PROTECTION, **change})
