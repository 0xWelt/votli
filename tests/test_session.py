"""Foreground requests share transport but never their arguments, permissions or replies."""

import asyncio
import io
import json
import sys
from typing import TYPE_CHECKING

from votli.core import transport
from votli.core.exchange import Exchange

from tests.fixtures.streams import Script
from tests.helpers import ID, LONG, PRODUCT, reply, run


if TYPE_CHECKING:
    from unittest.mock import Mock

    import pytest

    from votli.core import models as m


def test_session_reuses_only_pool(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], wire: Mock
) -> None:
    pools: list[transport.Pool] = []
    original = transport.Pool

    def open_pool(network: transport.Network) -> transport.Pool:
        pool = original(network)
        pools.append(pool)
        return pool

    monkeypatch.setattr(transport, 'Pool', open_pool)
    Script().install(monkeypatch)
    command = f'market get-ticker --symbol "{ID}"'
    wire.http.getresponse.side_effect = [
        reply({'instId': ID, 'last': price, 'ts': '1789000000000'}) for price in ('101', '102')
    ]
    monkeypatch.setattr(
        sys, 'stdin', io.StringIO(f'{command}\n\nmarket get-ticker\n{command}\nexit\n{command}\n')
    )
    assert run('session', '') == 0
    rows = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert [r['exitCode'] for r in rows] == [0, 2, 0]
    assert 'data' not in rows[1]
    assert [rows[i]['data'][0]['last'] for i in (0, 2)] == ['101', '102']
    assert len(pools) == 1
    assert pools[0].session.closed
    assert wire.http.request.call_count == 2
    wire.credentials.assert_not_called()


def test_session_scope(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], wire: Mock
) -> None:
    preview = LONG.replace('ANTUSDT', ID)
    invalid = [
        'session',
        'login',
        'status',
        'trade get-order --help',
        'market get-ticker -h',
        'market get-ticker --venue binance',
        '--product spot market get-ticker',
        'account get-positions',
        'trade get-order --symbol ' + ID + ' --order-id 123',
        'trade place-order "bad',
        preview + ' --submit',
        preview + ' --precheck',
    ]
    wire.http.getresponse.return_value = reply(PRODUCT)
    monkeypatch.setattr(
        sys, 'stdin', io.StringIO('\n'.join([*invalid, preview, preview + ' --check']))
    )
    assert run('--venue okx --product usdt_perpetual session', '') == 0
    rows = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert len(rows) == len(invalid) + 2
    assert all(not r['ok'] for r in rows[:-2])
    assert rows[-2]['status'] == rows[-1]['status'] == 'preview'
    assert not rows[-2]['productChecked']
    assert rows[-1]['productChecked']
    wire.credentials.assert_not_called()
    assert wire.http.request.call_count == 1
    assert wire.http.request.call_args.args[0] == 'GET'
    assert 'OK-ACCESS-KEY' not in wire.http.request.call_args.kwargs['headers']


def test_session_json_lines(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], wire: Mock
) -> None:
    invalid = [
        'exit',
        'null',
        '{}',
        '[1]',
        '{"id":"1","id":"2","argv":[]}',
        '{"id":"bad id","argv":[]}',
        '{"id":"a","argv":[1]}',
        '{"id":"a","argv":"login"}',
        '{"id":"a","argv":[],"submit":true}',
        '{"id":true,"argv":[]}',
        '{"id":"a","argv":["\\n"]}',
    ]
    commands = {
        'bad': ['market', 'get-ticker'],
        'blocked': ['trade', 'get-open-orders'],
        'q.1': ['market', 'get-ticker', '--symbol', ID],
    }
    wire.http.getresponse.return_value = reply({'instId': ID, 'last': '101', 'ts': '1789000000000'})
    lines = invalid + [json.dumps({'id': key, 'argv': args}) for key, args in commands.items()]
    monkeypatch.setattr(sys, 'stdin', io.StringIO('\n'.join(lines)))
    assert run('session --jsonl', '') == 0
    rows = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert [r['id'] for r in rows] == [None] * len(invalid) + list(commands)
    assert all(not r['result']['ok'] for r in rows[:-1])
    assert rows[-1]['result']['data'][0]['last'] == '101'
    wire.http.request.assert_called_once()
    wire.credentials.assert_not_called()


def test_concurrent_public_group(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], wire: Mock
) -> None:
    read = {'id': 'one', 'argv': ['market', 'get-ticker', '--symbol', ID]}
    second = read | {'id': 'two'}
    invalid = [
        [read, read],
        [read, {'id': 'write', 'argv': LONG.split()}],
        [read, {'id': 'private', 'argv': ['account', 'get-positions']}],
        [read | {'id': str(i)} for i in range(9)],
    ]
    group = [read, {'id': 'bad', 'argv': ['market', 'get-ticker']}, second]
    lines = [*invalid, group, read]
    monkeypatch.setattr(sys, 'stdin', io.StringIO('\n'.join(json.dumps(p) for p in lines)))
    original = Exchange.execute
    barrier = asyncio.Event()
    running = 0
    counts = []

    async def overlap(self: Exchange, request: m.Request) -> m.Result:
        nonlocal running
        running += 1
        counts.append(running)
        if running == 2:
            barrier.set()
        await asyncio.wait_for(barrier.wait(), 2)
        result = await original(self, request)
        running -= 1
        return result

    wire.http.getresponse.return_value = reply({'instId': ID, 'last': '100', 'ts': '1789000000000'})
    monkeypatch.setattr(Exchange, 'execute', overlap)
    Script().install(monkeypatch)
    assert run('session --jsonl', '') == 0
    rows = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert [(r['id'], r['result']['ok']) for r in rows] == [(None, False)] * len(invalid) + [
        ('one', True),
        ('bad', False),
        ('two', True),
        ('one', True),
    ]
    assert counts == [1, 2, 1]
    assert wire.http.request.call_count == 3
    wire.credentials.assert_not_called()
