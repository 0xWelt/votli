"""One native request for a group. IDs, views and sequence checks stay per instrument."""

import asyncio
import json
import time
from typing import TYPE_CHECKING

import pytest

from votli import OKX
from votli.core.events import Exit

from tests.fixtures import spot as fx
from tests.fixtures.streams import Script
from tests.helpers import ID, run
from tests.rest_helpers import Wire


if TYPE_CHECKING:
    from unittest.mock import Mock

    from votli.core.values import Row


OTHER = 'ETH-USDT-SWAP'


def ack(symbol: str, key: str = '1') -> Row:
    return {'event': 'subscribe', 'arg': {'channel': 'tickers', 'instId': symbol}, 'id': key}


def ticker(symbol: str, price: str) -> Row:
    return {
        'arg': ack(symbol)['arg'],
        'data': [
            {
                'instId': symbol,
                'instType': 'SWAP',
                'last': price,
                'ts': str(time.time_ns() // 1_000_000),
                'bidPx': '10',
                'askPx': '11',
            }
        ],
    }


def test_okx_partial_ack_and_independent_views(monkeypatch: pytest.MonkeyPatch, wire: Mock) -> None:
    ws = Script()
    ws.install(monkeypatch)

    async def check() -> None:
        async with OKX() as ex:
            stream = ex.market.watch_ticker(symbol=('ANTUSDT', OTHER), follow=True)
            first = asyncio.create_task(anext(stream))
            sub = await ws.request()
            assert sub['args'] == [ack(ID)['arg'], ack(OTHER)['arg']]
            assert ws.sent.empty()
            ws.push(ack(OTHER), ticker(OTHER, '12'), ack(ID), ticker(ID, '13'))
            assert (await first)['instId'] == OTHER
            assert (await anext(stream))['instId'] == ID
            for symbol, price in ((ID, '13'), (OTHER, '12')):
                result = await ex.market.get_ticker(symbol=symbol)
                assert result.final['transport'] == 'ws'
                assert result.final['data']
                assert price in str(result.final['data'])
            ws.push(OSError('lost'))
            gap = await anext(stream)
            assert gap['type'] == 'gap'
            assert gap['instIds'] == [ID, OTHER]
            assert await ws.request() == sub
            ws.push(ack(ID), ack(OTHER), ticker(ID, '15'))
            assert (await anext(stream))['instId'] == ID
            await stream.aclose()

    asyncio.run(check())
    assert len(ws.opened) == ws.closed == 2
    wire.connect.assert_not_called()


def test_rejected_member_never_returns_partial_success(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    ws = Script()
    ws.install(monkeypatch)
    ws.push(ack(ID), ticker(ID, '1'), {'event': 'error', 'id': '1', 'code': '60012'})
    assert run(f'market watch-ticker --symbol {ID} --symbol {OTHER}', '') == Exit.FAILED
    final = json.loads(capsys.readouterr().out)
    assert not final['ok']
    assert ws.sent.get_nowait()['op'] == 'subscribe'
    if not ws.sent.empty():
        assert ws.sent.get_nowait()['op'] == 'unsubscribe'
    assert ws.sent.empty()


def test_shared_member_survives_group_cancel(monkeypatch: pytest.MonkeyPatch) -> None:
    ws = Script()
    ws.install(monkeypatch)

    async def check() -> None:
        async with OKX() as ex:
            group = ex.market.watch_ticker(symbol=(ID, OTHER), follow=True)
            ws.push(ack(ID), ack(OTHER), ticker(ID, '1'))
            await anext(group)
            await ws.request()
            single = ex.market.watch_ticker(symbol=ID, follow=True)
            step = asyncio.create_task(anext(single))
            await asyncio.sleep(0)
            await group.aclose()
            unsubscribe = await ws.request()
            assert unsubscribe['op'] == 'unsubscribe'
            assert unsubscribe['args'] == [ack(OTHER)['arg']]
            ws.push(ack(OTHER, '2') | {'event': 'unsubscribe'}, ticker(ID, '2'))
            assert (await step)['instId'] == ID
            await single.aclose()

    asyncio.run(check())


@pytest.mark.parametrize(
    'flags',
    [
        '--symbol ANTUSDT --symbol ' + ID,
        '--symbol ' + ID + ' --symbol other/swap',
        '--symbol ' + ID + ' --symbol ' + ID,
    ],
)
def test_group_rejected_before_network(flags: str, wire: Mock) -> None:
    assert run('market watch-ticker', flags) == Exit.INVALID_ARGUMENTS
    wire.connect.assert_not_called()
    wire.credentials.assert_not_called()


def test_binance_one_control_per_group(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    api = Wire(monkeypatch, 'binance', fx.ORIGINS['binance'])
    base = fx.SPECS['binance']
    api.reply({'symbols': [base | {'symbol': 'ETHUSDT', 'baseAsset': 'ETH'}, base]})
    socket = Script()
    socket.install(monkeypatch)
    trade = {'e': 'trade', 't': 31, 'm': False, 'T': 1789200000000, 'p': '100', 'q': '1'}
    socket.push(
        {'id': 1, 'result': None},
        trade | {'s': 'BTCUSDT'},
        trade | {'s': 'BTCUSDT'},
        trade | {'s': 'ETHUSDT'},
    )
    assert (
        run(
            fx.prefix('binance') + 'market watch-trades',
            '--symbol BTCUSDT --symbol ETHUSDT --max-events 2',
        )
        == 0
    )
    a, b, end = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert [a['baseUnit'], b['baseUnit']] == ['BTC', 'ETH']
    assert end['received'] == 2
    assert socket.sent.get_nowait()['params'] == ['btcusdt@trade', 'ethusdt@trade']
    if not socket.sent.empty():
        removal = socket.sent.get_nowait()
        assert removal['method'] == 'UNSUBSCRIBE'
        assert removal['params'] == ['btcusdt@trade', 'ethusdt@trade']
    assert socket.sent.empty()
    assert len(api.calls) == 1
    assert json.loads(api.params()['symbols'][0]) == ['BTCUSDT', 'ETHUSDT']
