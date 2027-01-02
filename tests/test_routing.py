import asyncio
import io
import json
import sys
import time
from typing import TYPE_CHECKING

import pytest

from votli import OKX
from votli.core import models as m
from votli.core import routing
from votli.core.errors import UnsupportedError

from tests.fixtures.streams import Script
from tests.helpers import ID, reply, run


if TYPE_CHECKING:
    from unittest.mock import Mock


ARG = {'channel': 'tickers', 'instId': ID}
ACK = {'event': 'subscribe', 'arg': ARG, 'id': '1'}


def tick(age: int = 0) -> dict[str, object]:
    return {
        'arg': ARG,
        'data': [
            {
                'instId': ID,
                'instType': 'SWAP',
                'last': '12',
                'bidPx': '11',
                'askPx': '13',
                'ts': str(time.time_ns() // 1_000_000 - age),
            }
        ],
    }


def test_auto_view_scope(monkeypatch: pytest.MonkeyPatch, wire: Mock) -> None:
    socket = Script()
    socket.install(monkeypatch)
    wire.http.getresponse.return_value = reply({'instId': ID, 'last': '14', 'ts': '1789000000000'})

    async def read() -> None:
        async with OKX() as same, OKX() as other:
            updates = same.market.watch_ticker(symbol=ID, follow=True)
            socket.push(ACK, tick())
            current = await anext(updates)
            current['data'] = []
            result = await same.market.get_ticker(symbol='ANTUSDT')
            assert result.final['transport'] == 'ws'
            assert result.final['action'] == 'get_ticker'
            assert result.final['data']
            wire.connect.assert_not_called()
            with same.using_transport('rest'):
                rest = await same.market.get_ticker(symbol=ID)
                assert rest.final['data'] != result.final['data']
            assert (await same.market.get_ticker(symbol=ID)).final == result.final
            assert (await other.market.get_ticker(symbol=ID)).final == rest.final
            socket.push(OSError('disconnect'))
            assert (await anext(updates))['type'] == 'gap'
            assert (await same.market.get_ticker(symbol=ID)).final == rest.final
            await updates.aclose()
        assert wire.http.request.call_count == 3

    asyncio.run(read())


def test_stale_and_forced(monkeypatch: pytest.MonkeyPatch, wire: Mock) -> None:
    socket = Script()
    socket.install(monkeypatch)
    wire.http.getresponse.return_value = reply({'instId': ID, 'last': '14'})

    async def check() -> None:
        async with OKX() as market:
            socket.push(ACK, tick(5000))
            updates = market.market.watch_ticker(symbol=ID, follow=True)
            await anext(updates)
            result = await market.market.get_ticker(symbol=ID)
            assert result.final['data'] == [{'last': '14'}]
            with (
                market.using_transport('ws'),
                pytest.raises(UnsupportedError, match='No equivalent'),
            ):
                await market.market.get_recent_trades(symbol=ID)
            await updates.aclose()
            assert (await market.market.get_ticker(symbol=ID)).final == result.final
        assert wire.http.request.call_count == 2

    asyncio.run(check())


def test_cli_overrides(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], wire: Mock
) -> None:
    ws = Script()
    ws.install(monkeypatch)
    ws.push(ACK, tick())
    cmd = 'market get-ticker --symbol ' + ID
    assert run('--transport ws ' + cmd, '') == 0
    result = json.loads(capsys.readouterr().out)
    assert result['transport'] == 'ws'
    assert result['action'] == 'get_ticker'
    assert result['data'][0]['last'] == '12'
    assert run('--transport rest market watch-trades --symbol ' + ID, '') == 3
    assert run('--transport ws trade get-open-orders --symbol ' + ID, '') == 3
    capsys.readouterr()
    with pytest.raises(SystemExit) as error:
        run('--transport invalid ' + cmd, '')
    assert error.value.code == 2
    capsys.readouterr()
    assert len(ws.opened) == 1
    wire.connect.assert_not_called()
    wire.credentials.assert_not_called()


def test_session_mode_does_not_leak(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], wire: Mock
) -> None:
    ws = Script()
    ws.install(monkeypatch)
    wire.http.getresponse.return_value = reply({'instId': ID, 'last': '14'})
    args = ['market', 'get-ticker', '--symbol', ID]
    packets = [{'id': 'a', 'argv': ['--transport', 'rest', *args]}, {'id': 'b', 'argv': args}]
    monkeypatch.setattr(sys, 'stdin', io.StringIO(json.dumps(packets)))
    ws.push(ACK, tick())
    assert run('--transport ws session --jsonl', '') == 0
    a, b = [json.loads(s) for s in capsys.readouterr().out.splitlines()]
    assert (a['result']['transport'], b['result']['transport']) == ('rest', 'ws')
    assert wire.http.request.call_count == 1


def test_depth_must_match(monkeypatch: pytest.MonkeyPatch, wire: Mock) -> None:
    socket = Script()
    socket.install(monkeypatch)
    book_arg = {'channel': 'books', 'instId': ID}

    async def check() -> None:
        async with OKX() as ex:
            socket.push(
                ACK | {'arg': book_arg},
                {
                    'arg': book_arg,
                    'action': 'snapshot',
                    'data': [
                        {
                            'seqId': 3,
                            'prevSeqId': -1,
                            'asks': [['10', '2']],
                            'bids': [['9', '1']],
                            'ts': str(time.time_ns() // 1_000_000),
                        }
                    ],
                },
            )
            updates = ex.market.watch_order_book(symbol=ID, limit=1, follow=True)
            await anext(updates)
            assert (await ex.market.get_order_book(symbol=ID, limit=1)).final['sequence'] == '3'
            assert ex.pool is not None
            assert (
                await ex.pool.views.lookup(ex, ex.pool, m.GetOrderBook(symbol=ID, limit=5), 'auto')
                is None
            )
            await updates.aclose()

    asyncio.run(check())
    wire.connect.assert_not_called()


def test_warm_repeated_queries(monkeypatch: pytest.MonkeyPatch, wire: Mock) -> None:
    ws = Script()
    ws.install(monkeypatch)
    monkeypatch.setattr(routing, 'IDLE_SECONDS', 0.15)
    monkeypatch.setattr(routing, 'MAX_WARM', 1)
    wire.http.getresponse.return_value = reply({'instId': ID, 'last': '14'})

    async def check() -> None:
        async with OKX() as ex:
            assert ex.pool is not None
            views = ex.pool.views
            views.keep_warm = True
            with ex.using_transport('rest'):
                await ex.market.get_ticker(symbol=ID)
                await ex.market.get_ticker(symbol=ID)
            assert not views.recent
            assert not views.warm
            assert (await ex.market.get_ticker(symbol=ID)).final['data'] == [{'last': '14'}]
            assert not views.warm
            assert (await ex.market.get_ticker(symbol=ID)).final['data'] == [{'last': '14'}]
            assert (await ws.request())['args'] == [ARG]
            entry = next(iter(views.warm.values()))
            ws.push(ACK, tick())
            await asyncio.wait_for(entry.changed.wait(), 2)
            assert (await ex.market.get_ticker(symbol=ID)).final['transport'] == 'ws'
            assert views.reserve(ex, m.WatchTicker(symbol='OTHER', follow=True), 'auto') is None
            assert not views.recent
            assert len(views.warm) == 1
            assert ws.sent.empty()
            done, _ = await asyncio.wait({entry.task}, timeout=2)
            assert done == {entry.task}
            assert not views.active
            assert not views.warm
            assert ws.closed == 1
            assert (await ex.market.get_ticker(symbol=ID)).final['data'] == [{'last': '14'}]

    asyncio.run(check())
    assert wire.http.request.call_count == 5
    wire.credentials.assert_not_called()


def test_sequential_forced_ws_session(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], wire: Mock
) -> None:
    ws = Script()
    ws.install(monkeypatch)
    command = 'market get-ticker --symbol ' + ID
    monkeypatch.setattr(sys, 'stdin', io.StringIO(f'{command}\n{command}\nexit\n'))
    ws.push(ACK, tick())
    assert run('--transport ws session', '') == 0
    output = [json.loads(s) for s in capsys.readouterr().out.splitlines()]
    assert [r['transport'] for r in output] == ['ws', 'ws']
    assert len(ws.opened) == ws.closed == 1
    assert [ws.sent.get_nowait()['op'] for _ in range(ws.sent.qsize())] in (
        ['subscribe'],
        ['subscribe', 'unsubscribe'],
    )
    wire.connect.assert_not_called()
    wire.credentials.assert_not_called()


def test_session_status_reconnect(monkeypatch: pytest.MonkeyPatch, wire: Mock) -> None:
    sock = Script()
    sock.install(monkeypatch)

    async def check() -> None:
        async with OKX() as ex:
            assert ex.session_status() == {'views': [], 'connections': []}
            watch = ex.market.watch_ticker(symbol=ID, follow=True)
            sock.push(ACK, tick(5000))
            await anext(watch)
            first = ex.session_status()
            connections = first['connections']
            views = first['views']
            assert isinstance(connections, list)
            assert isinstance(views, list)
            assert connections[0]['state'] == 'connected'
            assert connections[0]['reconnects'] == 0
            assert connections[0]['subscriptions'][0]['confirmed']
            assert connections[0]['subscriptions'][0]['lastUpdateAgeMs'] >= 0
            assert not views[0]['reusable']
            sock.push(OSError('disconnect'))
            assert (await anext(watch))['type'] == 'gap'
            offline = ex.session_status()['connections']
            assert isinstance(offline, list)
            assert offline[0]['state'] == 'reconnecting'
            sub = offline[0]['subscriptions'][0]
            assert not sub['confirmed']
            assert sub['lastUpdateAgeMs'] is None
            await sock.request()
            await sock.request()
            sock.push(ACK, tick())
            await anext(watch)
            status = ex.session_status()
            restored = status['connections']
            assert isinstance(restored, list)
            assert restored[0]['reconnects'] == 1
            assert status['views'] == [
                {'action': 'watch_ticker', 'instId': ID, 'warm': False, 'reusable': True}
            ]
            await watch.aclose()
            assert ex.session_status()['views'] == []
            assert 'closed' in str(ex.session_status()['connections'])
        with pytest.raises(RuntimeError, match='async with'):
            ex.session_status()

    asyncio.run(check())
    wire.connect.assert_not_called()
    wire.credentials.assert_not_called()
