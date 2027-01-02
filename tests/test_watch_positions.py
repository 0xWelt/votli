import asyncio
import json
from typing import TYPE_CHECKING

import pytest

from votli import OKX
from votli.exchanges.okx import client as api
from votli.exchanges.okx.private_account import Positions

from tests.fixtures.private_streams import ACK, ARG, LOGIN, install
from tests.helpers import ID, reply, run


if TYPE_CHECKING:
    from unittest.mock import Mock


TOPIC = ARG | {'channel': 'positions'}
SUBSCRIBED = ACK | {'arg': TOPIC}
POS = {
    'instId': ID,
    'instType': 'SWAP',
    'posId': '19',
    'mgnMode': 'isolated',
    'posSide': 'short',
    'pos': '4.50',
    'ccy': 'USDT',
    'markPx': '102',
    'uTime': '1780000000000',
}


def test_hedge_sides_and_explicit_zero(
    monkeypatch: pytest.MonkeyPatch, wire: Mock, capsys: pytest.CaptureFixture[str]
) -> None:
    socket = install(monkeypatch)
    wire.http.getresponse.return_value = reply(POS)
    other = POS | {'posId': '20', 'posSide': 'long'}
    stale = POS | {'pos': '99', 'uTime': '1779999999999', 'pTime': '1780000000020'}
    closed = POS | {'pos': '0', 'uTime': '1780000000010'}
    socket.push(
        LOGIN,
        SUBSCRIBED,
        {'arg': TOPIC, 'eventType': 'snapshot', 'data': [POS, other]},
        {'arg': TOPIC, 'eventType': 'event_update', 'data': [stale, closed]},
    )
    assert run('account watch-positions --symbol ANTUSDT', '--max-events 2') == 0
    baseline, opened, zero, final = [
        json.loads(line) for line in capsys.readouterr().out.splitlines()
    ]
    assert baseline['data'][0]['pos'] == '4.50'
    assert opened['type'] == 'position'
    assert opened['data'][0]['posSide'] == 'long'
    assert zero['data'][0]['posSide'] == 'short'
    assert zero['data'][0]['pos'] == '0'
    assert zero['quantityUnit'] == 'contract'
    assert final['received'] == 2
    assert wire.http.request.call_args.args[:2] == ('GET', api.POSITIONS + '?instId=' + ID)


def test_position_refresh_after_gap(monkeypatch: pytest.MonkeyPatch, wire: Mock) -> None:
    socket = install(monkeypatch)
    net = POS | {'posSide': 'net', 'pos': '-4'}
    wire.http.getresponse.side_effect = [reply(net), reply()]

    async def check() -> None:
        async with OKX() as ex:
            socket.push(LOGIN, SUBSCRIBED)
            stream = ex.account.watch_positions(symbol=ID)
            assert '-4' in str((await anext(stream))['data'])
            socket.push(OSError('offline'), LOGIN, SUBSCRIBED)
            assert (await anext(stream))['type'] == 'gap'
            refresh = await anext(stream)
            assert refresh['recovery'] is True
            assert refresh['data'] == []
            socket.push({'arg': TOPIC, 'data': [net | {'pTime': '1780000000020', 'markPx': '101'}]})
            assert '101' in str((await anext(stream))['data'])
            await stream.aclose()

    asyncio.run(check())
    assert wire.http.request.call_count == 2


@pytest.mark.parametrize(
    'change',
    [
        {'pos': '-2'},
        {'posSide': 'other'},
        {'ccy': 'BTC'},
        {'instId': 'BTC-USD-SWAP'},
        {'pTime': 'bad'},
        {'posId': '0'},
    ],
)
def test_invalid_position(change: dict[str, str]) -> None:
    with pytest.raises(ValueError, match=r'.+'):
        Positions(ID).accept({**POS, **change})
