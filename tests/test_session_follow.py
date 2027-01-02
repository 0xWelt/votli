import asyncio
import io
import json
import os
import sys
from typing import TYPE_CHECKING

import pytest

from votli.cli.lines import lines

from tests.fixtures.streams import Script
from tests.helpers import ID, reply, run


if TYPE_CHECKING:
    from unittest.mock import Mock


def test_session_follow_and_cancel(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], wire: Mock
) -> None:
    ws = Script()
    ws.install(monkeypatch)
    args = ['market', 'watch-ticker', '--symbol', ID, '--follow']
    frames = [
        ('a', args),
        ('b', args),
        ('a', args),
        ('stop', ['unwatch', 'a']),
        ('bad', ['unwatch', 'missing']),
        ('q', ['market', 'get-ticker', '--symbol', ID]),
    ]
    wire.http.getresponse.return_value = reply({'instId': ID, 'last': '101', 'ts': '1789200000000'})
    monkeypatch.setattr(
        sys, 'stdin', io.StringIO('\n'.join(json.dumps({'id': k, 'argv': v}) for k, v in frames))
    )
    assert run('session --jsonl', '') == 0
    rows = [json.loads(s) for s in capsys.readouterr().out.splitlines()]
    assert [r['id'] for r in rows if r.get('event', {}).get('type') == 'started'] == ['a', 'b']
    assert [(r['id'], r['result']['status']) for r in rows if 'result' in r] == [
        (None, 'invalid_arguments'),
        ('a', 'stopped'),
        ('stop', 'ok'),
        ('bad', 'invalid_arguments'),
        ('q', 'ok'),
        ('b', 'stopped'),
    ]
    assert len(ws.opened) == 1
    assert ws.closed == 1
    wire.http.request.assert_called_once()
    wire.credentials.assert_not_called()


def test_plain_session_identifiers(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    ws = Script()
    ws.install(monkeypatch)
    monkeypatch.setattr(
        sys,
        'stdin',
        io.StringIO(f'market watch-trades --symbol {ID} --follow\nunwatch watch-1\nexit\n'),
    )
    assert run('session', '') == 0
    first, stopped, final = [json.loads(s) for s in capsys.readouterr().out.splitlines()]
    assert first['id'] == stopped['id'] == 'watch-1'
    assert stopped['result']['status'] == 'stopped'
    assert final['action'] == 'unwatch'


def test_empty_session(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    with open(os.devnull, encoding='utf8') as stream:
        monkeypatch.setattr(sys, 'stdin', stream)
        assert run('session', '') == 0
        assert not capsys.readouterr().out


@pytest.mark.skipif(os.name == 'nt', reason='POSIX readiness test')
def test_pipe_input_keeps_loop_alive(monkeypatch: pytest.MonkeyPatch) -> None:
    read, write = os.pipe()

    async def check() -> None:
        with os.fdopen(read) as source, os.fdopen(write, 'wb', buffering=0) as target:
            monkeypatch.setattr(sys, 'stdin', source)
            stream = lines()
            waiting = asyncio.create_task(anext(stream))
            await asyncio.sleep(0)
            assert not waiting.done()
            target.write(b'first\nsecond\nlast')
            assert await waiting == 'first'
            assert await anext(stream) == 'second'
            target.close()
            assert await anext(stream) == 'last'
            with pytest.raises(StopAsyncIteration):
                await anext(stream)

    asyncio.run(check())


@pytest.mark.parametrize('jsonl', [False, True])
def test_local_session_status(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], wire: Mock, *, jsonl: bool
) -> None:
    socket = Script()
    socket.install(monkeypatch)
    args = [
        ['session-status'],
        ['market', 'watch-trades', '--symbol', ID, '--follow'],
        ['session-status'],
        ['unwatch', '1' if jsonl else 'watch-1'],
        ['session-status'],
        ['session-status', 'extra'],
    ]
    commands = [
        json.dumps({'id': str(index), 'argv': tokens}) if jsonl else ' '.join(tokens)
        for index, tokens in enumerate(args)
    ]
    monkeypatch.setattr(sys, 'stdin', io.StringIO('\n'.join(commands)))
    assert run('session', '--jsonl' if jsonl else '') == 0
    frames = [json.loads(s) for s in capsys.readouterr().out.splitlines()]
    results = [r.get('result', r) for r in frames]
    before, during, after = [r for r in results if r.get('action') == 'session_status']
    assert before['connections'] == []
    assert during['watchIds'] == ['1' if jsonl else 'watch-1']
    assert after['watchIds'] == []
    assert results[-1]['status'] == 'invalid_arguments'
    assert len(socket.opened) == 1
    wire.credentials.assert_not_called()
    wire.connect.assert_not_called()
