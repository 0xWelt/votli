"""Order handoff over real local sockets. All exchange traffic is intercepted."""

import asyncio
import json
import os
import socket
import time
from typing import TYPE_CHECKING
from unittest.mock import Mock

import pytest

from votli import OKX
from votli.auth import profiles
from votli.cli import handoff, ipc, shared
from votli.cli.arguments import arguments
from votli.cli.protocol import Response
from votli.core import models as m
from votli.core import transport
from votli.core.events import Exit
from votli.exchanges.okx import client as api

from tests.fixtures.local_service import local_service, private_client
from tests.fixtures.okx_ratios import ACCEPT, FILLED, FIRST, SECOND, SPLIT, STOP
from tests.fixtures.order_wait import ALGO, Replay, execution
from tests.fixtures.private_streams import ACK, ARG, LOGIN
from tests.fixtures.streams import Script
from tests.helpers import CLIENT_ID, FAKES, ID, PRODUCT, reply, run


if TYPE_CHECKING:
    from votli.core.exchange import Exchange
    from votli.core.values import Row


pytestmark = pytest.mark.skipif(os.name != 'posix', reason='Local Unix sockets')
WAIT = '--submit --wait --timeout 1'
SINGLE = 'trade place-order --symbol ANTUSDT --side buy --position-side long --margin-mode isolated --quantity 1 --order-type limit --price 100'
BATCH = 'trade place-batch-orders --symbol ANTUSDT --side sell --position-side short --margin-mode cross --order 100 1 --order 102 2'


def test_wait_with_attached_ratios(
    monkeypatch: pytest.MonkeyPatch, wire: Mock, capsys: pytest.CaptureFixture[str]
) -> None:
    replay = Replay(monkeypatch, wire)
    replay.confirm()
    replay.order_updates = [{'arg': ARG, 'data': [execution({**FILLED}, '123', avgPx='100')]}]
    replay.algo_updates = [{'arg': ALGO, 'data': [STOP, SECOND, FIRST]}]
    wire.http.getresponse.side_effect = [
        reply(PRODUCT),
        reply({'posMode': 'long_short_mode', 'acctLv': '2'}),
        reply({'instId': ID, 'ts': str(time.time_ns() // 1_000_000), 'last': '101'}),
        reply(ACCEPT),
        reply(FIRST),
        reply(SECOND),
        reply(STOP),
    ]

    async def exercise() -> None:
        async with local_service(monkeypatch):
            with private_client(monkeypatch):
                assert await asyncio.to_thread(run, SPLIT, WAIT) == 0

    asyncio.run(exercise())
    io = capsys.readouterr()
    result = json.loads(io.out)
    assert not any(value in io.out + io.err for value in FAKES)
    assert result['events'] == [json.loads(io.err)]
    assert result['events'][0]['order'] == replay.orders_sent()[0]
    assert result['executionSource'] == 'ws'
    assert result['protectionStatus'] == 'live'
    assert len(replay.posts) == 1


def test_native_batch_preserves_partial_rejection(
    monkeypatch: pytest.MonkeyPatch, wire: Mock, capsys: pytest.CaptureFixture[str]
) -> None:
    replay = Replay(monkeypatch, wire)
    replay.confirm()
    one, two = (CLIENT_ID[:30] + i for i in ('01', '02'))
    source: Row = {
        'clOrdId': one,
        'sz': '1',
        'tdMode': 'cross',
        'side': 'sell',
        'posSide': 'short',
        'ordType': 'limit',
        'px': '100',
    }
    replay.order_updates = [{'arg': ARG, 'data': [execution(source, '101')]}]
    wire.http.getresponse.side_effect = [
        reply(PRODUCT),
        wire.config,
        reply(
            {'clOrdId': two, 'sCode': '51008'},
            {'clOrdId': one, 'ordId': '101', 'sCode': '0'},
            code='2',
        ),
    ]

    async def exercise() -> None:
        async with local_service(monkeypatch):
            with private_client(monkeypatch):
                assert await asyncio.to_thread(run, BATCH, WAIT) == Exit.PARTIAL

    asyncio.run(exercise())
    io = capsys.readouterr()
    result = json.loads(io.out)
    assert result['events'] == [json.loads(io.err)]
    assert result['events'][0]['orders'] == replay.orders_sent()
    first, second = result['results']
    assert first['executionSource'] == 'ws'
    assert second['status'] == 'rejected'
    assert len(replay.posts) == 1
    assert wire.http.request.call_args.args[:2] == ('POST', api.BATCH)


def test_refused_subscription_never_submits(
    monkeypatch: pytest.MonkeyPatch, wire: Mock, capsys: pytest.CaptureFixture[str]
) -> None:
    replay = Replay(monkeypatch, wire)
    replay.orders.push(LOGIN, {'event': 'error', 'id': '1', 'code': '60012', 'arg': ARG})
    wire.http.getresponse.return_value = reply(PRODUCT)

    async def exercise() -> None:
        async with local_service(monkeypatch):
            with private_client(monkeypatch):
                assert await asyncio.to_thread(run, SINGLE, WAIT) == Exit.FAILED

    asyncio.run(exercise())
    assert not replay.posts
    assert json.loads(capsys.readouterr().out)['status'] == 'not_sent'


def test_without_explicit_submit_and_wait_stays_local(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv('VOTLI_DAEMON')
    forbidden = Mock(side_effect=AssertionError('unexpected private IPC'))
    monkeypatch.setattr(profiles, 'selected', forbidden)
    monkeypatch.setattr(ipc, 'open_service', forbidden)
    for flags in ('', '--check', '--precheck', '--submit'):
        argv: list[str] = [*SINGLE.split(), *flags.split()]
        request = arguments('okx', 'usdt_perpetual', argv)
        assert isinstance(request, m.Write)
        assert shared.encode(OKX(), 'trade', request, 'auto') is None
    forbidden.assert_not_called()


@pytest.mark.parametrize(
    'fault',
    ['client-exit', 'lost-confirmation', 'bad-confirmation', 'changed-profile', 'lost-receipt'],
)
def test_no_replay_across_handoff_faults(
    fault: str, monkeypatch: pytest.MonkeyPatch, wire: Mock, capsys: pytest.CaptureFixture[str]
) -> None:
    ws = Script()
    ws.install(monkeypatch)
    ws.push(LOGIN, ACK)
    wire.http.getresponse.side_effect = [reply(PRODUCT), wire.config]
    original = handoff.submit
    original_send = transport.send
    affected: list[asyncio.StreamWriter] = []
    posts = []

    async def execute(
        venue: Exchange,
        request: m.Write,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
    ) -> m.Result:
        affected.append(writer)
        return await original(venue, request, reader, writer)

    async def send(
        method: str, url: str, headers: dict[str, str], body: bytes = b''
    ) -> transport.Response:
        if method == 'POST':
            item = json.loads(body)
            posts.append(item['clOrdId'])
            if fault == 'lost-receipt':
                affected[0].transport.abort()
            ws.push({'arg': ARG, 'data': [execution(item, '123')]})
            return transport.Response(200, reply(ACCEPT).read())
        return await original_send(method, url, headers, body)

    original_record = Response.record

    def record(response: Response, event: Row) -> None:
        original_record(response, event)
        if fault == 'client-exit' and event.get('status') == 'preview':
            raise OSError('Local client disappeared before confirmation')

    monkeypatch.setattr(Response, 'record', record)
    original_write = socket.socket.sendall

    def acknowledge(connection: socket.socket, payload: bytes, *_args: object) -> None:
        if len(payload) == 33:
            if fault == 'lost-confirmation':
                raise OSError('Local confirmation interrupted')
            if fault == 'changed-profile':
                account[0] = ('rotated', *FAKES[1:])
            if fault == 'bad-confirmation':
                payload = b'wrong\n'
        original_write(connection, payload)

    uncertain = fault in ('lost-confirmation', 'lost-receipt')
    account = [FAKES]
    monkeypatch.setattr(transport, 'send', send)
    monkeypatch.setattr(handoff, 'submit', execute)
    monkeypatch.setattr(socket.socket, 'sendall', acknowledge)

    async def exercise() -> None:
        async with local_service(monkeypatch):
            with private_client(monkeypatch), monkeypatch.context() as patch:
                patch.setattr(profiles, 'selected', lambda _name: account[0])
                rc = await asyncio.to_thread(run, SINGLE, WAIT)
                assert rc == (Exit.UNKNOWN if uncertain else Exit.FAILED)

    asyncio.run(exercise())
    result = json.loads(capsys.readouterr().out)
    assert len(affected) == 1
    assert result['events'][0]['order']['clOrdId'] == CLIENT_ID
    if uncertain:
        assert posts == ([CLIENT_ID] if fault == 'lost-receipt' else [])
        assert result['status'] == 'unknown'
        assert result['error']['nextAction'] == 'reconcile'
    else:
        assert not posts
        assert result['status'] == 'not_sent'


def test_distinct_orders_share_only_the_authenticated_connection(
    monkeypatch: pytest.MonkeyPatch, wire: Mock, capsys: pytest.CaptureFixture[str]
) -> None:
    ws = Script()
    ws.install(monkeypatch)
    controls = []
    posts = []

    async def control(packet: dict) -> None:
        controls.append(packet['op'])
        if packet['op'] == 'login':
            ws.push(LOGIN)
        else:
            ws.push({'id': packet['id'], 'event': packet['op'], 'arg': ARG})

    monkeypatch.setattr(ws, 'send_json', control)
    original = transport.send

    async def send(
        method: str, url: str, headers: dict[str, str], body: bytes = b''
    ) -> transport.Response:
        if method == 'POST':
            item = json.loads(body)
            posts.append(item['clOrdId'])
            oid = str(10 + len(posts))
            ws.push({'arg': ARG, 'data': [execution(item, oid)]})
            return transport.Response(
                200, reply({'clOrdId': item['clOrdId'], 'ordId': oid, 'sCode': '0'}).read()
            )
        return await original(method, url, headers, body)

    monkeypatch.setattr(transport, 'send', send)
    wire.http.getresponse.side_effect = [reply(PRODUCT), wire.config, reply(PRODUCT), wire.config]

    async def exercise() -> None:
        async with local_service(monkeypatch):
            for client in ('OrderOne', 'OrderTwo'):
                with private_client(monkeypatch):
                    assert (
                        await asyncio.to_thread(run, SINGLE + ' --client-id ' + client, WAIT) == 0
                    )
                    streams = capsys.readouterr()
                    output = json.loads(streams.out)
                    assert output['execution']['clOrdId'] == client
                    assert output['executionSource'] == 'ws'
                    assert output['events'] == [json.loads(streams.err)]

    asyncio.run(exercise())
    assert posts == ['OrderOne', 'OrderTwo']
    assert controls[:4] == ['login', 'subscribe', 'unsubscribe', 'subscribe']
    assert len(ws.opened) == ws.closed == 1
    wire.credentials.assert_not_called()


def test_direct_fallback_does_not_switch_accounts(
    monkeypatch: pytest.MonkeyPatch, wire: Mock, capsys: pytest.CaptureFixture[str]
) -> None:
    with private_client(monkeypatch), monkeypatch.context() as patch:
        patch.delenv('VOTLI_DAEMON')
        patch.setattr(profiles, 'selected', Mock(side_effect=[FAKES, ('other', *FAKES[1:])]))
        patch.setattr(ipc, 'open_service', lambda: None)
        assert run(SINGLE, WAIT) == Exit.FAILED
    assert json.loads(capsys.readouterr().out)['status'] == 'not_sent'
    wire.connect.assert_not_called()


def test_daemon_checks_write_scope_again(monkeypatch: pytest.MonkeyPatch) -> None:
    with private_client(monkeypatch), monkeypatch.context() as patch:
        patch.delenv('VOTLI_DAEMON')
        argv: list[str] = [*SINGLE.split(), *WAIT.split()]
        order = arguments('okx', 'usdt_perpetual', argv)
        assert isinstance(order, m.Write)
        raw = shared.encode(OKX(), 'trade', order, 'auto')
        assert raw is not None
        call = shared.Call.model_validate_json(raw)
        assert call.resolve() == (OKX, order)
        for bad in ({'submit': False}, {'wait': False}, {'check': True}, {'precheck': True}):
            params = json.dumps(json.loads(call.params) | bad)
            with pytest.raises(ValueError, match='cannot be forwarded'):
                call.model_copy(update={'params': params}).resolve()
        for invalid in (
            {'mode': 'rest'},
            {'mode': 'ws'},
            {'profile': None},
            {'action': 'cancel_order'},
        ):
            with pytest.raises(
                ValueError,
                match=r'cannot be forwarded|Wrong access scope|Unsupported shared operation',
            ):
                call.model_copy(update=invalid).resolve()
