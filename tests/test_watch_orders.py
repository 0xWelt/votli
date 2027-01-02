import asyncio
import base64
import hmac
import io
import json
import sys
from typing import TYPE_CHECKING

import pytest

from votli import OKX, UnsupportedError, create_exchange
from votli.auth import profiles
from votli.core.errors import RejectedError
from votli.exchanges.okx import client as api
from votli.exchanges.okx import private

from tests.fixtures.private_streams import ACK, ARG, FILLED, LIVE, LOGIN, PARTIAL, install
from tests.helpers import FAKES, ID, reply, run


if TYPE_CHECKING:
    from unittest.mock import Mock


def test_confirm_before_snapshot(monkeypatch: pytest.MonkeyPatch, wire: Mock) -> None:
    ws = install(monkeypatch)
    wire.http.getresponse.return_value = reply(PARTIAL)

    async def check() -> None:
        async with OKX() as ex:
            stream = ex.trade.watch_orders(symbol=ID)
            start = asyncio.create_task(anext(stream))
            login = await ws.request()
            assert login['op'] == 'login'
            payload = login['args'][0]
            message = (payload['timestamp'] + 'GET/users/self/verify').encode()
            assert (
                payload['sign']
                == base64.b64encode(hmac.digest(FAKES[1].encode(), message, 'sha256')).decode()
            )
            assert ws.sent.empty()
            ws.push(LOGIN)
            assert await ws.request() == {'id': '1', 'op': 'subscribe', 'args': [ARG]}
            wire.connect.assert_not_called()
            ws.push(ACK, {'arg': ARG, 'data': [LIVE, PARTIAL, FILLED, FILLED]})
            baseline = await start
            assert baseline['type'] == 'snapshot'
            assert baseline['data'] == [
                {k: v for k, v in PARTIAL.items() if k not in ('instId', 'instType')}
            ]
            event = await anext(stream)
            assert event['type'] == 'order'
            assert event['quantityUnit'] == 'contract'
            assert event['data'] == [
                {k: v for k, v in FILLED.items() if k not in ('instId', 'instType')}
            ]
            with pytest.raises(StopAsyncIteration):
                await anext(stream)
            assert ex.pool is not None
            with pytest.raises(ValueError, match='identity'):
                ex.pool.feed(
                    private.PRIVATE, login=private.Login(api.Auth('other', 'other', 'other'))
                )
            with pytest.raises(ValueError, match='origin'):
                ex.pool.feed(private.PRIVATE)

    asyncio.run(check())
    assert ws.opened == ['wss://ws.okx.com/ws/v5/private']
    assert ws.closed == 1
    assert wire.http.request.call_args.args[0] == 'GET'
    assert api.PENDING in wire.http.request.call_args.args[1]
    wire.credentials.assert_not_called()


def test_orders_cli_and_reconnect(
    monkeypatch: pytest.MonkeyPatch, wire: Mock, capsys: pytest.CaptureFixture[str]
) -> None:
    ws = install(monkeypatch)
    wire.http.getresponse.side_effect = [reply(LIVE), reply(), reply(FILLED)]
    later = LIVE | {'ordId': '92', 'debug': FAKES[1]}
    ws.push(LOGIN, ACK)

    async def demo() -> None:
        async with OKX() as ex:
            updates = ex.trade.watch_orders(symbol=ID)
            assert (await anext(updates))['type'] == 'snapshot'
            ws.push(OSError('disconnected'), LOGIN, ACK, {'arg': ARG, 'data': [LIVE, later]})
            assert (await anext(updates))['type'] == 'gap'
            recovered = await anext(updates)
            assert recovered['recovery'] is True
            assert 'filled' in str(recovered['data'])
            delta = await anext(updates)
            assert '92' in str(delta['data'])
            assert FAKES[1] not in json.dumps(delta)
            await updates.aclose()

    asyncio.run(demo())
    assert len(ws.opened) == ws.closed == 2
    assert api.ORDER_HISTORY in wire.http.request.call_args.args[1]
    ws.push(LOGIN, ACK, {'arg': ARG, 'data': [later]})
    wire.http.getresponse.side_effect = [reply()]
    assert run('trade watch-orders --symbol ' + ID, '') == 0
    stdout = capsys.readouterr().out
    assert not any(secret in stdout for secret in FAKES)
    snapshot, order, final = [json.loads(line) for line in stdout.splitlines()]
    assert snapshot['type'] == 'snapshot'
    assert order['data'][0]['ordId'] == '92'
    assert final['received'] == 1


def test_not_interactive_or_no_saved_account(monkeypatch: pytest.MonkeyPatch, wire: Mock) -> None:
    ws = install(monkeypatch)
    monkeypatch.setattr(profiles, 'selected', lambda _: None)
    cmd = 'trade watch-orders --symbol ' + ID
    assert run(cmd, '') == 1
    monkeypatch.setattr(sys, 'stdin', io.StringIO(cmd))
    assert run(cmd, '') == 1
    assert run('session', '') == 0
    assert not ws.opened
    wire.credentials.assert_not_called()
    wire.connect.assert_not_called()


def test_failed_login_and_scope(monkeypatch: pytest.MonkeyPatch, wire: Mock) -> None:
    ws = install(monkeypatch)
    ws.push({'event': 'error', 'code': '60009', 'msg': FAKES[0]})

    async def check() -> None:
        async with OKX() as ex:
            with pytest.raises(RejectedError, match='Subscription failed'):
                await anext(ex.trade.watch_orders(symbol=ID))
        async with create_exchange('okx', product='coin_perpetual') as inverse:
            with pytest.raises(UnsupportedError):
                await anext(inverse.trade.watch_orders(symbol='BTC-USD-SWAP'))

    asyncio.run(check())
    assert len(ws.opened) == ws.closed == ws.sent.qsize() == 1
    wire.connect.assert_not_called()


@pytest.mark.parametrize(
    'changes',
    [
        {'state': 'unexpected'},
        {'instId': 'BTC-USDT-SWAP'},
        {'ordId': '0'},
        {'uTime': ''},
        {'state': 'filled'},
        {'accFillSz': '10'},
    ],
)
def test_invalid_order(changes: dict[str, str]) -> None:
    with pytest.raises(ValueError, match=r'.+'):
        private.ordinary({**LIVE, **changes}, ID)


def test_disconnect_during_snapshot(monkeypatch: pytest.MonkeyPatch, wire: Mock) -> None:
    ws = install(monkeypatch)
    ws.push(LOGIN, ACK)
    blocked, resume = asyncio.Event(), asyncio.Event()
    original = api.get
    wire.http.getresponse.side_effect = [reply(LIVE), reply(), reply(FILLED)]

    async def delayed(path: str, auth: api.Auth, **params: str) -> list[dict[str, object]]:
        response = await original(path, auth, **params)
        if not blocked.is_set():
            blocked.set()
            await resume.wait()
        return response

    monkeypatch.setattr(api, 'get', delayed)

    async def scenario() -> None:
        async with OKX() as ex:
            stream = ex.trade.watch_orders(symbol=ID, follow=True)
            first = asyncio.create_task(anext(stream))
            await asyncio.wait_for(blocked.wait(), 2)
            ws.push(OSError('disconnect'))
            await ws.request()
            await ws.request()
            assert (await ws.request())['op'] == 'login'
            resume.set()
            assert (await first)['type'] == 'gap'
            ws.push(LOGIN, ACK)
            current = await anext(stream)
            assert current['type'] == 'snapshot'
            assert 'filled' in str(current['data'])
            assert 'live' not in str(current['data'])
            await stream.aclose()

    asyncio.run(scenario())
