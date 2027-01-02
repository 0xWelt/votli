"""The IPC layer must preserve freshness, operation scope and explicit routing."""

import asyncio
import json
import os
import time
from types import SimpleNamespace
from typing import TYPE_CHECKING

import pytest

from votli import OKX
from votli.cli import shared
from votli.core import models as m
from votli.core import routing
from votli.core.events import emit

from tests.fixtures.local_service import local_service
from tests.fixtures.streams import Script
from tests.helpers import ID, reply, run


if TYPE_CHECKING:
    from unittest.mock import Mock

    from votli.core.values import Row


pytestmark = pytest.mark.skipif(os.name != 'posix', reason='Local Unix sockets')


def test_consecutive_cli_reads(
    monkeypatch: pytest.MonkeyPatch, wire: Mock, capsys: pytest.CaptureFixture[str]
) -> None:
    ws = Script()
    ws.install(monkeypatch)
    wire.http.getresponse.return_value = reply({'instId': ID, 'last': '14'})
    command = 'market get-ticker --symbol ANTUSDT'
    now = time.time_ns()
    monkeypatch.setattr(
        routing, 'time', SimpleNamespace(monotonic=time.monotonic, time_ns=lambda: now)
    )

    async def query(mode: str) -> Row:
        assert await asyncio.to_thread(run, f'--transport {mode} {command}', '') == 0
        return json.loads(capsys.readouterr().out)

    async def exercise() -> None:
        nonlocal now
        async with local_service(monkeypatch):
            assert (await query('rest'))['transport'] == 'rest'
            assert (await query('auto'))['transport'] == 'rest'
            assert not ws.opened
            assert (await query('auto'))['transport'] == 'rest'
            sub = await ws.request()
            arg = {'channel': 'tickers', 'instId': ID}
            assert sub['args'] == [arg]
            ws.push(
                {'event': 'subscribe', 'arg': arg, 'id': sub['id']},
                {
                    'arg': arg,
                    'data': [
                        {
                            'instId': ID,
                            'instType': 'SWAP',
                            'last': '12',
                            'bidPx': '11',
                            'askPx': '13',
                            'ts': str(now // 1_000_000),
                        }
                    ],
                },
            )
            assert (await query('ws'))['transport'] == 'ws'
            assert (await query('auto'))['transport'] == 'ws'
            assert (await query('rest'))['transport'] == 'rest'
            now += 2_000_000_000
            assert (await query('auto'))['transport'] == 'rest'
            assert ws.sent.empty()

    asyncio.run(exercise())
    assert len(ws.opened) == ws.closed == 1
    assert wire.http.request.call_count == 5
    wire.credentials.assert_not_called()


def test_concurrent_socket_clients_share_one_matching_depth(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ws = Script()
    ws.install(monkeypatch)

    async def dispatch(_self: OKX, request: m.Request) -> int:
        assert isinstance(request, m.GetOrderBook)
        emit(instId=request.symbol, depth=request.limit, transport='rest')
        return 0

    monkeypatch.setattr(OKX, '_dispatch', dispatch)

    async def book(symbol: str = ID, depth: int = 1, mode: str = 'auto') -> Row:
        request = m.GetOrderBook(symbol=symbol, limit=depth)
        result = await asyncio.to_thread(shared.query, OKX(), 'market', request, mode)
        assert result is not None
        return result.final

    async def exercise() -> None:
        async with local_service(monkeypatch):
            first = asyncio.create_task(book(mode='ws'))
            second = asyncio.create_task(book(mode='ws'))
            sub = await ws.request()
            arg = {'channel': 'books', 'instId': ID}
            ws.push(
                {'id': sub['id'], 'event': 'subscribe', 'arg': arg},
                {
                    'arg': arg,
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
            assert (await first)['sequence'] == (await second)['sequence'] == '3'
            assert (await book())['transport'] == 'ws'
            assert (await book(depth=5))['transport'] == 'rest'
            assert (await book(symbol='BTC-USDT-SWAP'))['transport'] == 'rest'
            assert ws.sent.empty()

    asyncio.run(exercise())
    assert len(ws.opened) == ws.closed == 1
