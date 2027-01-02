"""Gate V4 USDT public subscriptions with synthetic decimal contracts."""

import asyncio
from typing import TYPE_CHECKING

import pytest

from votli import create_exchange
from votli.core.events import Exit
from votli.core.rest import one, rows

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
