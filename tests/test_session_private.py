import io
import json
import sys
from typing import TYPE_CHECKING
from unittest.mock import Mock

from votli.auth import profiles

from tests.fixtures.private_streams import ACK, ARG, FILLED, LOGIN, Console, install
from tests.helpers import FAKES, ID, reply, run


if TYPE_CHECKING:
    from collections.abc import Sequence

    import pytest


READ = 'trade get-order --symbol ANTUSDT --order-id 91'


def session(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], commands: Sequence[str]
) -> list[dict]:
    monkeypatch.setattr(sys, 'stdin', Console('\n'.join(commands)))
    assert run('session', '') == 0
    out = capsys.readouterr().out
    assert not any(s in out for s in FAKES)
    return [json.loads(s) for s in out.splitlines()]


def test_watch_then_exact_read(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], wire: Mock
) -> None:
    ws = install(monkeypatch)
    ws.push(LOGIN, ACK, {'arg': ARG, 'data': [FILLED]})
    wire.http.getresponse.side_effect = [reply(), reply(FILLED), reply({'instId': ID, 'pos': '3'})]
    snapshot, fill, end, order, pos = session(
        monkeypatch,
        capsys,
        ['trade watch-orders --symbol ANTUSDT', READ, 'account get-positions --symbol ' + ID],
    )
    assert snapshot['type'] == 'snapshot'
    assert fill['type'] == 'order'
    assert end['received'] == 1
    assert order['data'][0]['ordId'] == '91'
    assert pos['data'][0]['pos'] == '3'
    assert all(r.args[0] == 'GET' for r in wire.http.request.call_args_list)
    wire.credentials.assert_not_called()


def test_retains_one_profile(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], wire: Mock
) -> None:
    other = ('another-key', *FAKES[1:])
    selected = Mock(side_effect=[None, FAKES, other, FAKES])
    monkeypatch.setattr(profiles, 'selected', selected)
    wire.http.getresponse.return_value = reply(FILLED)
    output = session(monkeypatch, capsys, [READ] * 4)
    assert [o['ok'] for o in output] == [False, True, False, True]
    assert wire.http.request.call_count == 2
    wire.credentials.assert_not_called()


def test_private_rejected_before_profile(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], wire: Mock
) -> None:
    selected = Mock()
    monkeypatch.setattr(profiles, 'selected', selected)
    out = session(monkeypatch, capsys, ['account get-permissions', 'login', 'logout'])
    assert not any(o['ok'] for o in out)
    packets = [{'id': 'a', 'argv': READ.split()}]
    monkeypatch.setattr(sys, 'stdin', Console(json.dumps(packets)))
    assert run('session --jsonl', '') == 0
    assert not json.loads(capsys.readouterr().out)['result']['ok']
    selected.assert_not_called()
    wire.connect.assert_not_called()

    selected.return_value = FAKES
    wire.http.getresponse.return_value = reply(FILLED)
    monkeypatch.setattr(sys, 'stdin', io.StringIO(READ))
    assert run('session', '') == 0
    assert json.loads(capsys.readouterr().out)['data'][0]['ordId'] == '91'
    wire.credentials.assert_not_called()
    assert wire.http.request.call_count == 1


def test_session_capabilities(capsys: pytest.CaptureFixture[str], wire: Mock) -> None:
    assert run('capabilities', '') == 0
    records = json.loads(capsys.readouterr().out)['venues']
    for name, entry in records.items():
        trade = entry['commands']['trade']
        assert bool(trade['get-order'].get('interactiveSession')) == (name == 'okx')
    wire.connect.assert_not_called()


def test_session_status_does_not_expose_private_data(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], wire: Mock
) -> None:
    ws = install(monkeypatch)
    ws.push(LOGIN, ACK)
    wire.http.getresponse.return_value = reply()
    output = session(
        monkeypatch,
        capsys,
        [
            'trade watch-orders --symbol ANTUSDT --follow',
            'session-status',
            'unwatch watch-1',
        ],
    )
    health = next(item for item in output if item.get('action') == 'session_status')
    assert ID not in str(health)
    assert 'wss:' not in str(health)
    assert 'ordId' not in str(health)
    assert health['views'] == []
    feed = health['connections'][0]
    assert feed['private']
    assert feed['subscriptions'][0]['topic'] == 'orders'
