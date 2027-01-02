import asyncio
import json
import sys
from typing import TYPE_CHECKING

import pytest

from votli import OKX
from votli.core import streams, transport
from votli.exchanges.okx import client as api
from votli.exchanges.okx import private

from tests.fixtures.order_wait import execution
from tests.fixtures.private_streams import ACK, ARG, LOGIN, Console, install
from tests.helpers import FAKES, ID, PRODUCT, reply, run


if TYPE_CHECKING:
    from unittest.mock import Mock


CMD = 'trade place-order --symbol ANTUSDT --side buy --position-side long --margin-mode isolated --quantity 1 --order-type limit --price 100 --submit --wait --timeout 1 --client-id '


@pytest.mark.parametrize('deny', [False, True])
def test_two_waits_one_login(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], wire: Mock, *, deny: bool
) -> None:
    socket = install(monkeypatch)
    operations: list[str] = []
    submissions: list[str] = []

    async def control(data: dict) -> None:
        op = data['op']
        operations.append(op)
        if op == 'login':
            socket.push(LOGIN)
            return
        ack = {'event': op, 'id': data['id'], 'arg': data['args'][0]}
        if deny and op == 'subscribe' and operations.count(op) == 2:
            ack['event'] = 'error'
        socket.push(ack)

    monkeypatch.setattr(socket, 'send_json', control)
    intercept = transport.send

    async def send(
        method: str, url: str, headers: dict[str, str], body: bytes = b''
    ) -> transport.Response:
        if method == 'POST':
            item = json.loads(body)
            submissions.append(item['clOrdId'])
            oid = str(100 + len(submissions))
            socket.push({'arg': ARG, 'data': [execution(item, oid)]})
            return transport.Response(
                200, reply({'clOrdId': item['clOrdId'], 'ordId': oid, 'sCode': '0'}).read()
            )
        return await intercept(method, url, headers, body)

    monkeypatch.setattr(transport, 'send', send)
    wire.http.getresponse.side_effect = [reply(PRODUCT), wire.config, reply(PRODUCT), wire.config]
    monkeypatch.setattr(sys, 'stdin', Console(CMD + 'One\n' + CMD + 'Two'))
    assert run('session', '') == 0
    first, second = [json.loads(s) for s in capsys.readouterr().out.splitlines()]
    assert first['execution']['clOrdId'] == 'One'
    if deny:
        assert second['status'] == 'not_sent'
        assert submissions == ['One']
    else:
        assert second['execution']['clOrdId'] == 'Two'
        assert submissions == ['One', 'Two']
    assert operations[:4] == ['login', 'subscribe', 'unsubscribe', 'subscribe']
    assert len(socket.opened) == socket.closed == 1
    wire.credentials.assert_not_called()


def test_expired_connection_is_not_reused(monkeypatch: pytest.MonkeyPatch) -> None:
    socket = install(monkeypatch)
    monkeypatch.setattr(streams, 'IDLE_SECONDS', 0.1)

    async def run_two() -> None:
        async with OKX() as ex:
            assert ex.pool is not None
            feed = ex.pool.feed(private.PRIVATE, login=private.Login(api.Auth(*FAKES)))
            socket.push(LOGIN, ACK)
            async with feed.listen('orders:' + ID, notify=True, keep_open=True) as queue:
                assert isinstance(await queue.get(), streams.Ready)
            assert not feed.subscribers
            assert not feed.latest
            assert (await socket.request())['op'] == 'login'
            assert (await socket.request())['op'] == 'subscribe'
            remove = await socket.request()
            assert remove['op'] == 'unsubscribe'
            socket.push(ACK | {'event': 'unsubscribe', 'id': remove['id']})
            assert feed.task is not None
            completed, _ = await asyncio.wait({feed.task}, timeout=2)
            assert completed
            assert socket.closed == 1
            socket.push(LOGIN, ACK)
            async with feed.listen('orders:' + ID, notify=True) as queue:
                assert isinstance(await queue.get(), streams.Ready)
                assert (await socket.request())['op'] == 'login'
        assert len(socket.opened) == socket.closed == 2

    asyncio.run(run_two())


def test_wrong_ack_operation_does_not_arm(
    monkeypatch: pytest.MonkeyPatch, wire: Mock, capsys: pytest.CaptureFixture[str]
) -> None:
    socket = install(monkeypatch)
    socket.push(LOGIN, ACK | {'event': 'unsubscribe'})
    monkeypatch.setattr(sys, 'stdin', Console(CMD + 'Wrong'))
    assert run('session', '') == 0
    assert json.loads(capsys.readouterr().out)['status'] == 'not_sent'
    wire.connect.assert_not_called()
