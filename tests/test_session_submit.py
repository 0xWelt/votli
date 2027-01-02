import asyncio
import io
import json
import os
import sys
from typing import TYPE_CHECKING
from unittest.mock import Mock

import pytest

from votli import cli
from votli.auth import profiles
from votli.core import transport
from votli.exchanges.okx import client as api

from tests.fixtures.order_wait import Replay, execution
from tests.fixtures.private_streams import ARG, Console
from tests.helpers import CLIENT_ID, ID, PRODUCT, reply, run


if TYPE_CHECKING:
    from votli.core.values import Row


PLACE = 'trade place-order --symbol ANTUSDT --position-side short --side sell --margin-mode isolated --order-type limit --price 95 --quantity 1'
SUBMIT = PLACE + ' --submit --wait --timeout 1 --client-id Unique01'
READ = 'trade get-order --symbol ANTUSDT --order-id 11'
TARGET: Row = {
    'px': '95',
    'sz': '1',
    'clOrdId': 'Unique01',
    'tdMode': 'isolated',
    'posSide': 'short',
    'side': 'sell',
    'ordType': 'limit',
}
ACK = {'clOrdId': 'Unique01', 'ordId': '11', 'sCode': '0'}


@pytest.mark.parametrize('source', [Console, io.StringIO])
def test_submit_then_lookup_and_preview(
    source: type[io.StringIO],
    monkeypatch: pytest.MonkeyPatch,
    wire: Mock,
    capsys: pytest.CaptureFixture[str],
) -> None:
    replay = Replay(monkeypatch, wire)
    replay.confirm()
    fill = execution(TARGET, '11')
    replay.order_updates = [{'arg': ARG, 'data': [fill]}]
    wire.http.getresponse.side_effect = [reply(PRODUCT), wire.config, reply(ACK), reply(fill)]
    packets = [('a', SUBMIT), ('b', READ), ('a', SUBMIT), ('c', SUBMIT), ('d', PLACE)]
    lines = [json.dumps({'id': key, 'argv': cmd.split()}) for key, cmd in packets]
    monkeypatch.setattr(sys, 'stdin', source('\n'.join(lines)))
    assert run('session --jsonl', '') == 0
    output = capsys.readouterr()
    transcript = [json.loads(s) for s in output.out.splitlines()]
    assert [r['id'] for r in transcript] == ['a', 'b', 'a', 'c', 'd']
    sent, detail, repeated, reused, offline = [r['result'] for r in transcript]
    assert sent['events'] == [json.loads(output.err)]
    assert sent['events'][0]['order'] == replay.orders_sent()[0]
    assert sent['executionSource'] == 'ws'
    assert detail['data'][0]['state'] == 'filled'
    assert not repeated['ok']
    assert not reused['ok']
    assert offline['status'] == 'preview'
    assert not offline['events']
    assert len(replay.posts) == 1
    assert wire.http.request.call_count == 4


@pytest.mark.parametrize('first_route', [api.INSTRUMENTS, api.PENDING])
def test_batch_wait_with_active_watch(
    first_route: str,
    monkeypatch: pytest.MonkeyPatch,
    wire: Mock,
    capsys: pytest.CaptureFixture[str],
) -> None:
    replay = Replay(monkeypatch, wire)
    replay.confirm()
    first = TARGET | {'clOrdId': CLIENT_ID[:30] + '01'}
    second = TARGET | {'clOrdId': CLIENT_ID[:30] + '02', 'px': '96'}
    replay.order_updates = [{'arg': ARG, 'data': [execution(first, '11'), execution(second, '12')]}]
    responses = {
        api.PENDING: reply(),
        api.INSTRUMENTS: reply(PRODUCT),
        api.CONFIG: wire.config,
        api.BATCH: reply(
            {'clOrdId': first['clOrdId'], 'ordId': '11', 'sCode': '0'},
            {'clOrdId': second['clOrdId'], 'ordId': '12', 'sCode': '0'},
        ),
    }
    wire.http.getresponse.side_effect = lambda: responses[
        wire.http.request.call_args.args[1].split('?')[0]
    ]
    intercept = transport.send
    first_done = asyncio.Event()

    async def exchange(
        method: str, url: str, headers: dict[str, str], body: bytes = b''
    ) -> transport.Response:
        path = url.removeprefix(api.ORIGIN).split('?')[0]
        if path != first_route:
            await asyncio.wait_for(first_done.wait(), 2)
        response = await intercept(method, url, headers, body)
        if path == first_route:
            first_done.set()
        return response

    monkeypatch.setattr(transport, 'send', exchange)
    cmd = 'trade place-batch-orders --symbol ANTUSDT --position-side short --side sell --margin-mode isolated --order 95 1 --order 96 1 --wait --timeout 1 --submit'
    watch = 'trade watch-orders --symbol ANTUSDT --follow'
    monkeypatch.setattr(sys, 'stdin', Console('\n'.join([watch, cmd, 'unwatch watch-1', 'exit'])))
    assert run('session', '') == 0
    frames = [json.loads(s) for s in capsys.readouterr().out.splitlines()]
    result = next(r for r in frames if r.get('action') == 'place_batch_orders')
    assert result['ok']
    assert wire.http.request.call_args_list[0].args[1].startswith(first_route)
    assert [r['executionSource'] for r in result['results']] == ['ws', 'ws']
    assert len(replay.orders.opened) == replay.orders.closed == 1
    assert len(replay.posts) == 1


@pytest.mark.parametrize(
    'line',
    [
        'trade cancel-order --symbol ANTUSDT --order-ids 11 --submit',
        'account set-leverage --symbol ANTUSDT --leverage 3 --margin-mode cross --submit',
        '--venue okx ' + SUBMIT,
    ],
)
def test_no_unrelated_actions(
    line: str, monkeypatch: pytest.MonkeyPatch, wire: Mock, capsys: pytest.CaptureFixture[str]
) -> None:
    selected = Mock()
    monkeypatch.setattr(profiles, 'selected', selected)
    monkeypatch.setattr(sys, 'stdin', Console(line))
    assert run('session', '') == 0
    assert not json.loads(capsys.readouterr().out)['ok']
    selected.assert_not_called()
    wire.connect.assert_not_called()


def test_real_pipe_uses_saved_profile_and_keeps_preview_separate(
    monkeypatch: pytest.MonkeyPatch, wire: Mock
) -> None:
    profiles.save('okx', lambda: ('pipe-key', 'pipe-secret', 'pipe-passphrase'))
    line = json.dumps(
        {'id': 'first', 'argv': [*PLACE.split(), '--submit', '--client-id', 'Unique01']}
    )
    wire.http.getresponse.side_effect = [reply(PRODUCT), wire.config, reply(ACK)]
    stdout, stderr = io.StringIO(), io.StringIO()
    read, write = os.pipe()
    with os.fdopen(read, encoding='utf8') as source, monkeypatch.context() as patch:
        with os.fdopen(write, 'w', encoding='utf8') as sender:
            sender.write(line + '\n' + line)
        patch.setattr(sys, 'stdin', source)
        patch.setattr(sys, 'stdout', stdout)
        patch.setattr(sys, 'stderr', stderr)
        patch.setattr(sys, 'argv', ['vt', 'session', '--jsonl'])
        assert cli.main() == 0
    sent, repeated = map(json.loads, stdout.getvalue().splitlines())
    assert sent['id'] == repeated['id'] == 'first'
    assert sent['result']['status'] == 'accepted'
    assert sent['result']['events'] == [json.loads(stderr.getvalue())]
    assert not repeated['result']['ok']
    assert 'pipe-' not in stdout.getvalue() + stderr.getvalue()
    posts = [r for r in wire.http.request.call_args_list if r.args[0] == 'POST']
    assert len(posts) == 1
    assert posts[0].kwargs['headers']['OK-ACCESS-KEY'] == 'pipe-key'
    wire.credentials.assert_not_called()


def test_piped_submission_requires_saved_profile(
    monkeypatch: pytest.MonkeyPatch, wire: Mock, capsys: pytest.CaptureFixture[str]
) -> None:
    selected = Mock(return_value=None)
    monkeypatch.setattr(profiles, 'selected', selected)
    monkeypatch.setattr(sys, 'stdin', io.StringIO(SUBMIT))
    assert run('session', '') == 0
    assert json.loads(capsys.readouterr().out)['status'] == 'not_sent'
    selected.assert_called_once_with('okx')
    wire.credentials.assert_not_called()
    wire.connect.assert_not_called()


def test_receipt_survives_preflight_error(
    monkeypatch: pytest.MonkeyPatch, wire: Mock, capsys: pytest.CaptureFixture[str]
) -> None:
    replay = Replay(monkeypatch, wire)
    replay.confirm()
    wire.http.getresponse.side_effect = [reply(PRODUCT | {'instId': ID, 'state': 'suspend'})]
    monkeypatch.setattr(sys, 'stdin', Console(SUBMIT + '\n' + PLACE))
    assert run('session', '') == 0
    output = capsys.readouterr()
    failed, preview = [json.loads(s) for s in output.out.splitlines()]
    assert failed['status'] == 'not_sent'
    assert failed['events'] == [json.loads(output.err)]
    assert preview['status'] == 'preview'
    assert not replay.posts


def test_interrupt_reports_once_without_replay(
    monkeypatch: pytest.MonkeyPatch, wire: Mock, capsys: pytest.CaptureFixture[str]
) -> None:
    replay = Replay(monkeypatch, wire)
    replay.confirm()
    wire.http.getresponse.side_effect = [reply(PRODUCT), wire.config, asyncio.CancelledError()]
    packet = json.dumps({'id': 'uncertain', 'argv': SUBMIT.split()})
    monkeypatch.setattr(sys, 'stdin', Console(packet + '\n' + packet))
    assert run('session --jsonl', '') == 130
    raw, _ = capsys.readouterr()
    first = json.loads(raw)
    assert first['id'] == 'uncertain'
    assert first['result']['status'] == 'unknown'
    assert first['result']['error']['nextAction'] == 'reconcile'
    assert len(replay.posts) == 1
