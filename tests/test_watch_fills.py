import asyncio
import json
from typing import TYPE_CHECKING

import pytest

from votli import OKX
from votli.exchanges.okx import client as api
from votli.exchanges.okx.private import Fills

from tests.fixtures.private_streams import ACK, ARG, FILLED, LIVE, LOGIN, PARTIAL, install
from tests.helpers import ID, reply, run


if TYPE_CHECKING:
    from unittest.mock import Mock


FIRST = PARTIAL | {
    'tradeId': '70',
    'fillPx': '10',
    'fillSz': '1',
    'fillTime': '1780000000005',
    'fee': '-1',
    'feeCcy': 'USDT',
}
LAST = FILLED | {
    'tradeId': '71',
    'fillPx': '11',
    'fillSz': '2',
    'fillTime': '1780000000010',
    'fee': '-3',
    'fillFee': '-2',
    'fillFeeCcy': 'USDT',
}


def test_distinct_fills(
    monkeypatch: pytest.MonkeyPatch, wire: Mock, capsys: pytest.CaptureFixture[str]
) -> None:
    ws = install(monkeypatch)
    wire.http.getresponse.return_value = reply(FIRST)
    next_order = FIRST | {'tradeId': '72', 'ordId': '92'}
    ws.push(LOGIN, ACK, {'arg': ARG, 'data': [LIVE, FIRST, LAST, LAST, next_order]})
    assert run('trade watch-fills --symbol ' + ID, '--max-events 2') == 0
    baseline, delta, later, final = [json.loads(s) for s in capsys.readouterr().out.splitlines()]
    assert baseline['data'][0]['fee'] == '-1'
    assert baseline['type'] == 'snapshot'
    assert delta['type'] == 'fill'
    assert delta['data'][0]['fillSz'] == '2'
    assert delta['data'][0]['tradeId'] == '71'
    assert delta['data'][0]['fee'] == '-2'
    assert 'fee' not in later['data'][0]
    assert final['received'] == 2
    assert final['gaps'] == 0
    assert api.FILLS in wire.http.request.call_args.args[1]
    wire.http.request.assert_called_once()


def test_shared_order_topic(monkeypatch: pytest.MonkeyPatch, wire: Mock) -> None:
    ws = install(monkeypatch)
    wire.http.getresponse.return_value = reply()

    async def scenario() -> None:
        async with OKX() as ex:
            ws.push(LOGIN, ACK)
            orders = ex.trade.watch_orders(symbol=ID)
            fills = ex.trade.watch_fills(symbol=ID)
            assert (await anext(orders))['type'] == 'snapshot'
            assert (await anext(fills))['type'] == 'snapshot'
            assert (await ws.request())['op'] == 'login'
            assert (await ws.request())['args'] == [ARG]
            assert ws.sent.empty()
            ws.push({'arg': ARG, 'data': [FIRST, LAST]})
            assert (await anext(orders))['type'] == 'order'
            await orders.aclose()
            assert ws.closed == 0
            assert (await anext(fills))['type'] == 'fill'
            await fills.aclose()
            assert ws.closed == 1

    asyncio.run(scenario())


def test_missing_quantity_rechecks_exact_order(monkeypatch: pytest.MonkeyPatch, wire: Mock) -> None:
    ws = install(monkeypatch)
    wire.http.getresponse.side_effect = [reply(), reply(LAST, FIRST)]

    async def scenario() -> None:
        async with OKX() as ex:
            ws.push(LOGIN, ACK, {'arg': ARG, 'data': [FILLED | {'fillSz': '0'}, FILLED, LAST]})
            stream = ex.trade.watch_fills(symbol=ID)
            assert (await anext(stream))['data'] == []
            assert (await anext(stream))['reason'] == 'incomplete_fill'
            recovered = await anext(stream)
            assert recovered['recovery'] is True
            assert isinstance(recovered['data'], list)
            assert [r['tradeId'] for r in recovered['data']] == ['70', '71']
            assert 'ordId=91' in wire.http.request.call_args.args[1]
            await stream.aclose()

    asyncio.run(scenario())
    assert wire.http.request.call_count == 2


@pytest.mark.parametrize(
    ('key', 'value'),
    [('fillPx', '0'), ('fillTime', 'no'), ('tradeId', 'x'), ('instId', 'other'), ('fillSz', '10')],
)
def test_invalid_fill(key: str, value: str) -> None:
    tracker = Fills(ID)
    with pytest.raises(ValueError, match=r'.+'):
        tracker.accept({**FIRST, key: value})
