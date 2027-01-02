import asyncio
import json
import os
from typing import TYPE_CHECKING
from unittest.mock import Mock

import pytest

from votli import OKX
from votli.auth import profiles
from votli.cli import ipc, shared
from votli.core import models as m
from votli.core.events import caller_connected, emit, require_caller
from votli.registry import adapter_for

from tests.fixtures.local_service import local_service, private_client
from tests.fixtures.private_streams import FILLED
from tests.helpers import FAKES, ID, reply, run


if TYPE_CHECKING:
    from collections.abc import Generator

    from votli.core.exchange import Exchange


pytestmark = pytest.mark.skipif(os.name != 'posix', reason='Local Unix sockets')
READ = 'trade get-order --symbol ANTUSDT --order-id 91'
ORDER = m.GetOrder(symbol=ID, order_id='91')


@pytest.fixture(scope='module', autouse=True)
def check_profile_teardown() -> Generator[None]:
    # Check after the function-scoped monkeypatches have unwound, even if
    # another xdist worker runs the subsequent account tests.
    selected = profiles.selected
    yield
    assert profiles.selected is selected


def test_private_reads_without_terminal_recheck_identity(
    monkeypatch: pytest.MonkeyPatch, wire: Mock, capsys: pytest.CaptureFixture[str]
) -> None:
    wire.http.getresponse.return_value = reply(FILLED)

    async def exercise() -> None:
        async with local_service(monkeypatch):
            with private_client(monkeypatch), monkeypatch.context() as patch:
                for _ in range(2):
                    assert await asyncio.to_thread(run, READ, '') == 0
                    result = json.loads(capsys.readouterr().out)
                    assert result['data'][0]['ordId'] == '91'
                    assert not any(value in str(result) for value in FAKES)
                private = shared.encode(OKX(), 'trade', ORDER, 'auto')
                assert private
                assert all(v.encode() not in private for v in FAKES)
                patch.setattr(profiles, 'selected', lambda _name: None)
                assert await asyncio.to_thread(run, READ, '') == 1
                assert not json.loads(capsys.readouterr().out)['ok']

    asyncio.run(exercise())
    assert caller_connected.get() is None
    assert wire.http.request.call_count == 2
    wire.credentials.assert_not_called()


def test_separate_pools_for_public_and_private_reads(monkeypatch: pytest.MonkeyPatch) -> None:
    seen = []

    async def dispatch(self: Exchange, req: m.Request) -> int:
        if isinstance(req, m.GetOrder):
            require_caller()
        seen.append(self.pool)
        emit(status='ok')
        return 0

    async def exercise() -> None:
        monkeypatch.setattr(OKX, '_dispatch', dispatch)
        async with local_service(monkeypatch):
            with private_client(monkeypatch):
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
            with private_client(monkeypatch), monkeypatch.context() as patch:
                patch.setattr(profiles, 'selected', Mock(side_effect=[FAKES, changed]))
                with pytest.raises(ValueError, match='profile changed'):
                    await asyncio.to_thread(shared.query, OKX(), 'trade', ORDER, 'auto')

    asyncio.run(exercise())
    wire.connect.assert_not_called()


def test_disconnected_client_cannot_use_a_saved_profile(monkeypatch: pytest.MonkeyPatch) -> None:
    never = Mock(side_effect=AssertionError('unexpected profile access'))
    monkeypatch.setattr(profiles, 'selected', never)
    with caller_connected.set(lambda: False):
        with pytest.raises(ValueError, match='disconnected'):
            profiles.saved_identity('okx')
        with pytest.raises(ValueError, match='disconnected'):
            profiles.credential('okx')
    never.assert_not_called()


def test_no_private_daemon_for_unsaved_account(monkeypatch: pytest.MonkeyPatch) -> None:
    with private_client(monkeypatch), monkeypatch.context() as patch:
        patch.delenv('VOTLI_DAEMON')
        patch.setattr(profiles, 'selected', lambda _venue: None)
        patch.setattr(ipc, 'open_service', Mock(side_effect=AssertionError))
        assert shared.query(OKX(), 'trade', ORDER, 'auto') is None
