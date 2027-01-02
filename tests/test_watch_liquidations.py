import json
from typing import TYPE_CHECKING

import pytest

from votli.core.events import Exit

from tests.fixtures.streams import Script
from tests.helpers import ID, run


if TYPE_CHECKING:
    from unittest.mock import Mock


ARG = {'channel': 'liquidation-orders', 'instType': 'SWAP'}
ACK = {'arg': ARG, 'id': '1', 'event': 'subscribe'}
DETAIL = {'side': 'buy', 'posSide': 'short', 'bkPx': '18.50', 'sz': '2.5', 'ts': '1789300000000'}
RECORD = {'instId': ID, 'instType': 'SWAP', 'details': [DETAIL]}
CMD = 'market watch-liquidations'


def test_native_swap_scope(
    monkeypatch: pytest.MonkeyPatch, wire: Mock, capsys: pytest.CaptureFixture[str]
) -> None:
    ws = Script()
    ws.install(monkeypatch)
    ws.push(
        ACK,
        {
            'arg': ARG,
            'data': [RECORD | {'instId': 'BTC-USD-SWAP'}, RECORD | {'details': [DETAIL, DETAIL]}],
        },
    )
    assert run(CMD, '--duration 1 --max-events 1') == 0
    item, final = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert item['nativeScope'] == 'SWAP'
    assert item['instId'] == ID
    assert item['sampled']
    assert item['quantityUnit'] == 'contract'
    assert len(item['data']) == 2
    assert item['data'][0]['quantity'] == '2.5'
    assert item['data'][0]['priceSource'] == 'bkPx'
    assert final['received'] == 1
    assert ws.sent.get_nowait()['args'] == [ARG]
    wire.credentials.assert_not_called()
    wire.connect.assert_not_called()


@pytest.mark.parametrize(
    'bad',
    [
        {'instType': 'SPOT'},
        {'instFamily': 'other'},
        {'details': []},
        {'details': [DETAIL | {'sz': '0'}]},
        {'details': [DETAIL | {'side': 'none'}]},
    ],
)
def test_invalid_liquidation(monkeypatch: pytest.MonkeyPatch, bad: dict[str, object]) -> None:
    ws = Script()
    ws.install(monkeypatch)
    ws.push(ACK, {'arg': ARG, 'data': [RECORD | bad]})
    assert run(CMD, '') == Exit.FAILED


def test_reject_substitute_scope(wire: Mock, capsys: pytest.CaptureFixture[str]) -> None:
    assert run(CMD, '--symbol ' + ID) == Exit.UNSUPPORTED
    assert json.loads(capsys.readouterr().out)['error']['capability'] == 'liquidation_symbol'
    assert run('--venue okx capabilities', '') == 0
    info = json.loads(capsys.readouterr().out)
    assert (
        info['venues']['okx']['commands']['market']['watch-liquidations']['nativeScope'] == 'SWAP'
    )
    wire.credentials.assert_not_called()
    wire.connect.assert_not_called()
