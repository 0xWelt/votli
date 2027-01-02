import asyncio
import json
import os
import socket
import stat
from contextlib import AsyncExitStack
from typing import TYPE_CHECKING
from unittest.mock import Mock

import pytest

from votli import OKX
from votli.cli import ipc, shared
from votli.cli.service import Service
from votli.core import models as m
from votli.core.events import emit
from votli.registry import adapter_for

from tests.fixtures.local_service import local_service
from tests.helpers import ID, LONG, reply, run


if TYPE_CHECKING:
    from pathlib import Path

    from votli.core.exchange import Exchange


pytestmark = pytest.mark.skipif(os.name != 'posix', reason='Local Unix sockets')


def test_distinct_clients_share_only_the_matching_pool(monkeypatch: pytest.MonkeyPatch) -> None:
    spot = adapter_for('okx', 'spot')
    seen = []

    async def dispatch(self: Exchange, request: m.Request) -> int:
        seen.append(self.pool)
        assert isinstance(request, m.GetTicker)
        emit(instId=request.symbol)
        return 0

    async def exercise() -> None:
        monkeypatch.setattr(OKX, '_dispatch', dispatch)
        monkeypatch.setattr(spot, '_dispatch', dispatch)
        async with local_service(monkeypatch) as path:

            async def query(venue: Exchange, symbol: str) -> str:
                result = await asyncio.to_thread(
                    shared.query, venue, 'market', m.GetTicker(symbol=symbol), 'auto'
                )
                assert result is not None
                return str(result.final['instId'])

            symbols = [ID, 'ETH-USDT-SWAP', 'BTC-USDT-SWAP']
            assert await asyncio.gather(*(query(OKX(), s) for s in symbols)) == symbols
            assert stat.S_IMODE(path.stat().st_mode) == 0o600
            assert await query(spot(), 'BTC-USDT') == 'BTC-USDT'
            assert seen[0] is seen[1] is seen[2]
            assert seen[3] is not seen[0]
            assert not seen[0].session.closed

    asyncio.run(exercise())
    assert all(pool.session.closed for pool in seen)


def test_cli_preserves_output_and_errors(
    monkeypatch: pytest.MonkeyPatch, wire: Mock, capsys: pytest.CaptureFixture[str]
) -> None:
    wire.http.getresponse.return_value = reply({'instId': ID, 'last': '14', 'ts': '1789000000000'})
    command = '--transport rest market get-ticker --symbol ANTUSDT'
    assert run(command, '') == 0
    direct = json.loads(capsys.readouterr().out)

    async def exercise() -> None:
        async with local_service(monkeypatch):
            assert await asyncio.to_thread(run, command, '') == 0
            assert json.loads(capsys.readouterr().out) == direct
            rc = await asyncio.to_thread(
                run, '--transport ws market get-instrument --symbol ANTUSDT', ''
            )
            assert rc == 3
            assert json.loads(capsys.readouterr().out)['status'] == 'unsupported'

    asyncio.run(exercise())
    assert wire.http.request.call_count == 2


@pytest.mark.parametrize(
    ('module', 'action'),
    [
        ('trade', 'place_order'),
        ('account', 'get_balance'),
        ('market', 'watch_orders'),
        ('market', 'get_balance'),
        ('market', 'missing'),
        ('login', 'login'),
    ],
)
def test_service_rejects_out_of_scope_requests(module: str, action: str, wire: Mock) -> None:
    async def exercise() -> None:
        async with AsyncExitStack() as stack:
            service = Service(stack)
            packet = shared.Call(
                venue='okx',
                product='usdt_perpetual',
                module=module,
                action=action,
                params='{}',
                mode='auto',
            )
            assert (
                await service.execute(packet.model_dump_json().encode(), Mock(), Mock())
            ).startswith(b'!')
            assert not service.venues

    asyncio.run(exercise())
    wire.connect.assert_not_called()
    wire.credentials.assert_not_called()


def test_offline_operations_stay_local(monkeypatch: pytest.MonkeyPatch, wire: Mock) -> None:
    start = Mock(side_effect=AssertionError('Unexpected service'))
    monkeypatch.setattr(ipc, 'open_service', start)
    assert run(LONG, '') == 0
    assert run('--venue okx capabilities', '') == 0
    start.assert_not_called()
    wire.connect.assert_not_called()


def test_fallback_only_before_handoff(
    monkeypatch: pytest.MonkeyPatch, wire: Mock, capsys: pytest.CaptureFixture[str]
) -> None:
    command = 'market get-ticker --symbol ANTUSDT'
    wire.http.getresponse.return_value = reply({'instId': ID, 'last': '14', 'ts': '1789000000000'})
    monkeypatch.delenv('VOTLI_DAEMON')
    monkeypatch.setattr(ipc, 'endpoint', Mock(side_effect=PermissionError))
    assert run(command, '') == 0
    capsys.readouterr()
    client, server = socket.socketpair()
    with client, server:
        server.shutdown(socket.SHUT_WR)
        monkeypatch.setattr(ipc, 'open_service', lambda: client)
        assert run(command, '') == 1
        assert not json.loads(capsys.readouterr().out)['ok']
        assert json.loads(server.recv(4096))['action'] == 'get_ticker'
    assert wire.http.request.call_count == 1


def test_stale_listener_and_idle_cleanup(monkeypatch: pytest.MonkeyPatch) -> None:
    async def exercise() -> None:
        async with local_service(monkeypatch, idle=0.05) as path:
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as abandoned:
                abandoned.bind(str(path))
            sock = await asyncio.to_thread(ipc.open_service)
            assert sock is not None
            with sock:
                await asyncio.sleep(0.1)
                assert path.exists()
                sock.sendall(b'{}\n')
                assert (await asyncio.to_thread(sock.recv, 1024)).startswith(b'!')

    asyncio.run(exercise())


def test_runtime_identity_and_untrusted_root(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    original = ipc.endpoint()
    monkeypatch.setenv('HOME', str(tmp_path / 'elsewhere'))
    assert ipc.endpoint() != original
    monkeypatch.setattr(ipc, 'Path', lambda _: tmp_path)
    folder = tmp_path / f'votli-{os.geteuid()}'
    folder.mkdir()
    folder.chmod(0o755)
    with pytest.raises(PermissionError):
        ipc.endpoint()


def test_unrelated_path_is_preserved(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.delenv('VOTLI_DAEMON')
    path = tmp_path / 'keep'
    path.write_text('unrelated')
    monkeypatch.setattr(ipc, 'endpoint', lambda: path)
    assert ipc.open_service() is None
    assert path.read_text() == 'unrelated'
