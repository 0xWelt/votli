import asyncio
import json
import os
import socket
import sys
from typing import TYPE_CHECKING
from unittest.mock import Mock

import pytest

from votli import OKX
from votli.auth import profiles
from votli.auth.terminal import require_terminal
from votli.cli import ipc, presence, shared
from votli.core import models as m
from votli.core.events import caller_terminal, emit
from votli.registry import adapter_for

from tests.fixtures.local_service import local_service
from tests.fixtures.local_terminal import local_terminal
from tests.fixtures.private_streams import FILLED
from tests.helpers import FAKES, ID, reply, run


if TYPE_CHECKING:
    from collections.abc import Generator

    from votli.core.exchange import Exchange


pytestmark = pytest.mark.skipif(os.name != 'posix', reason='Local Unix sockets')
READ = 'trade get-order --symbol ANTUSDT --order-id 91'
ORDER = m.GetOrder(symbol=ID, order_id='91')


@pytest.fixture(scope='module', autouse=True)
def check_terminal_teardown() -> Generator[None]:
    # Check after the function-scoped monkeypatches have unwound, even if
    # another xdist worker runs the subsequent account tests.
    selected, descriptors = profiles.selected, presence.descriptors
    yield
    assert profiles.selected is selected
    assert presence.descriptors is descriptors


def test_private_reads_recheck_terminal_and_identity(
    monkeypatch: pytest.MonkeyPatch, wire: Mock, capsys: pytest.CaptureFixture[str]
) -> None:
    wire.http.getresponse.return_value = reply(FILLED)

    async def exercise() -> None:
        async with local_service(monkeypatch):
            with local_terminal(monkeypatch), monkeypatch.context() as patch:
                for _ in range(2):
                    assert await asyncio.to_thread(run, READ, '') == 0
                    result = json.loads(capsys.readouterr().out)
                    assert result['data'][0]['ordId'] == '91'
                    assert not any(value in str(result) for value in FAKES)
                private = shared.encode(OKX(), 'trade', ORDER, 'auto')
                assert private
                assert all(v.encode() not in private for v in FAKES)
                patch.setattr(sys.stdin, 'isatty', lambda: False)
                never = Mock(side_effect=AssertionError('before credential lookup'))
                patch.setattr(profiles, 'selected', never)
                assert await asyncio.to_thread(run, READ, '') == 1
                never.assert_not_called()

    asyncio.run(exercise())
    assert caller_terminal.get() is None
    assert wire.http.request.call_count == 2
    wire.credentials.assert_not_called()


def test_separate_pools_for_public_and_private_reads(monkeypatch: pytest.MonkeyPatch) -> None:
    seen = []

    async def dispatch(self: Exchange, req: m.Request) -> int:
        if isinstance(req, m.GetOrder):
            require_terminal()
        seen.append(self.pool)
        emit(status='ok')
        return 0

    async def exercise() -> None:
        monkeypatch.setattr(OKX, '_dispatch', dispatch)
        async with local_service(monkeypatch):
            with local_terminal(monkeypatch):
                for module, request in [
                    ('trade', ORDER),
                    ('market', m.GetTicker(symbol=ID)),
                    ('trade', ORDER),
                ]:
                    assert (
                        await asyncio.to_thread(shared.query, OKX(), module, request, 'auto')
                        is not None
                    )
                assert seen[0] is seen[2]
                assert seen[0] is not seen[1]
            public = adapter_for('hyperliquid', 'spot')
            assert shared.eligible(public, 'account', public.operations['account']['get_balance'])

    asyncio.run(exercise())


@pytest.mark.parametrize('changed', [None, ('other-account', *FAKES[1:])])
def test_profile_change_during_handoff(
    monkeypatch: pytest.MonkeyPatch, wire: Mock, changed: tuple[str, ...] | None
) -> None:
    async def exercise() -> None:
        async with local_service(monkeypatch):
            with local_terminal(monkeypatch), monkeypatch.context() as patch:
                patch.setattr(profiles, 'selected', Mock(side_effect=[FAKES, changed]))
                with pytest.raises(ValueError, match='profile changed'):
                    await asyncio.to_thread(shared.query, OKX(), 'trade', ORDER, 'auto')

    asyncio.run(exercise())
    wire.connect.assert_not_called()


def test_ipc_rejects_non_terminal_descriptors(monkeypatch: pytest.MonkeyPatch, wire: Mock) -> None:
    async def exercise() -> None:
        async with local_service(monkeypatch):
            with (
                local_terminal(monkeypatch) as terminal,
                socket.socket() as invalid,
                monkeypatch.context() as patch,
            ):
                patch.setattr(
                    presence, 'descriptors', lambda: [terminal, terminal, invalid.fileno()]
                )
                selected = Mock(return_value=FAKES)
                patch.setattr(profiles, 'selected', selected)
                with pytest.raises(ValueError, match='terminal descriptors'):
                    await asyncio.to_thread(shared.query, OKX(), 'trade', ORDER, 'auto')
                selected.assert_called_once_with('okx')

    asyncio.run(exercise())
    wire.connect.assert_not_called()


def test_no_private_daemon_for_unsaved_account(monkeypatch: pytest.MonkeyPatch) -> None:
    with local_terminal(monkeypatch), monkeypatch.context() as patch:
        patch.delenv('VOTLI_DAEMON')
        patch.setattr(profiles, 'selected', lambda _venue: None)
        patch.setattr(ipc, 'open_service', Mock(side_effect=AssertionError))
        assert shared.query(OKX(), 'trade', ORDER, 'auto') is None
