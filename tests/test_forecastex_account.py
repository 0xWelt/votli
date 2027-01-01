"""Broker-bound scope, pacing, portfolio and quote flags. No online access."""

import asyncio
import json
from typing import TYPE_CHECKING
from unittest.mock import AsyncMock

import pytest

from votli import create_exchange

from tests.helpers import run
from tests.test_forecastex import DETAIL, KEY, PREFIX, login


if TYPE_CHECKING:
    from votli.core.values import Row

    from tests.rest_helpers import Wire


ACCOUNT = PREFIX + 'account '
ACC = ' --account U101'
PERMS = ACCOUNT + 'get-permissions' + ACC
CASH = ACCOUNT + 'get-balance' + ACC
POS = ACCOUNT + 'get-positions' + ACC + KEY
QUOTE = PREFIX + 'market get-ticker' + KEY
STATUS: Row = {'authenticated': True, 'connected': True, 'competing': False, 'MAC': 'SENSITIVE'}
INFO: Row = {
    'accounts': ['U101', 'U102'],
    'selectedAccount': 'U101',
    'isPaper': False,
    'acctProps': {'U101': {'allowCustomerTime': False}},
    'sessionId': 'SENSITIVE',
    'allowFeatures': {'allowEventContract': True, 'allowEventTrading': True, 'showGFIS': True},
}
MEMBERS = [{'id': 'U101', 'accountId': 'U101'}, {'accountId': 'U102'}]
USD: Row = {
    'acctcode': 'U101',
    'currency': 'USD',
    'settledcash': -20.3,
    'cashbalance': 155.02,
    'sessionid': 'SENSITIVE',
}
POSITION: Row = {
    'acctId': 'U101',
    'conid': 409,
    'position': 7.0,
    'currency': 'USD',
    'realizedPnl': 2.1,
    'assetClass': 'OPT',
    'isEventContract': True,
    'undConid': 206,
    'model': '',
}
SNAP: Row = {
    'conid': 409,
    '84': '0.54',
    '86': '0.56',
    '85': '12',
    '88': '9',
    '31': '0.55',
    '6509': 'RpB',
    '_updated': 1798766040000,
    'server_id': 'SENSITIVE',
}
UNDER = [{'conid': '206', 'symbol': 'RWT'}]


@pytest.fixture
def api(monkeypatch: pytest.MonkeyPatch) -> Wire:
    return login(monkeypatch)


def test_scope(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    api.reply(STATUS, INFO)
    assert run(PERMS, '') == 0
    out = capsys.readouterr().out
    assert json.loads(out)['allowEventTrading'] is True
    assert 'SENSITIVE' not in out
    assert 'U102' not in out
    assert api.calls[0][0] == 'POST'
    assert api.calls[0][1].endswith('/iserver/auth/status')
    assert api.body(0) == {}
    assert api.calls[1][0] == 'GET'
    assert api.calls[1][1].endswith('/iserver/accounts')


@pytest.mark.parametrize('key', ['authenticated', 'connected', 'competing', 'fail'])
def test_no_session_takeover(api: Wire, key: str) -> None:
    api.reply(STATUS | {key: not STATUS.get(key)})
    assert run(PERMS, '') != 0
    assert len(api.calls) == 1
    assert api.calls[0][1].endswith('/auth/status')


def test_broker_boundaries(api: Wire) -> None:
    api.reply(
        STATUS,
        INFO,
        STATUS,
        INFO,
        [{'id': 'U102', 'accountId': 'U102'}],
        STATUS,
        INFO,
        MEMBERS,
        {'USD': USD | {'acctcode': 'U102'}},
    )
    assert run(PERMS.replace('U101', 'U102'), '') != 0
    assert run(CASH, '') != 0
    assert run(CASH, '') != 0
    assert not api.queue
    assert all(method == 'GET' or url.endswith('/auth/status') for method, url, _, _ in api.calls)


def test_account(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    api.reply(
        STATUS,
        INFO,
        MEMBERS,
        {'USD': USD, 'BASE': {'currency': 'EUR'}},
        STATUS,
        INFO,
        MEMBERS,
        DETAIL,
        [POSITION],
    )
    assert run(CASH, '') == 0
    out = capsys.readouterr().out
    assert 'SENSITIVE' not in out
    assert 'EUR' not in out
    assert json.loads(out)['settledcash'] == '-20.3'
    assert api.calls[-1][1].endswith('/portfolio/U101/ledger')
    assert run(POS, '') == 0
    data = json.loads(capsys.readouterr().out)['data']
    assert data[0]['position'] == '7'
    assert data[0]['side'] == 'Y'
    assert api.calls[-1][1].endswith('/portfolio/U101/position/409')


@pytest.mark.parametrize(
    'change',
    [
        {'acctId': 'U102'},
        {'isEventContract': False},
        {'position': 0.5},
        {'conid': 410},
        {'undConid': 101},
        {'assetClass': 'STK'},
    ],
)
def test_wrong_position(api: Wire, change: Row) -> None:
    api.reply(STATUS, INFO, MEMBERS, DETAIL, [POSITION | change])
    assert run(POS, '') != 0


@pytest.mark.parametrize(
    ('code', 'timeline'),
    [('RpB', 'realtime'), ('D', 'delayed'), ('Z', 'frozen'), ('Y', 'frozen_delayed')],
)
def test_quote(api: Wire, capsys: pytest.CaptureFixture[str], code: str, timeline: str) -> None:
    api.reply(STATUS, INFO, DETAIL, UNDER, [{'conid': 409}], [SNAP | {'6509': code}])
    assert run(QUOTE, '') == 0
    out = capsys.readouterr().out
    assert 'SENSITIVE' not in out
    data = json.loads(out)
    assert data['timeline'] == timeline
    assert data['bid'] == '0.54'
    assert data['bidSize'] == '9'
    assert data['askSize'] == '12'
    assert ('warning' in data) == (timeline != 'realtime')
    assert api.calls[3][1].endswith('secdef/search?symbol=RWT')
    assert api.params()['conids'] == ['409']
    assert len(api.calls) == 6


def test_incomplete(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    api.reply(STATUS, INFO, DETAIL, UNDER, [{'conid': 409, '6509': 'N'}])
    assert run(QUOTE, '') == 6
    assert len(api.calls) == 5
    result = json.loads(capsys.readouterr().out)
    assert result['error']['nextAction'] == 'inspect_read'
    assert '提交' not in result['error']['message']
    assert '查单' not in result['error']['message']
    api.reply(STATUS, INFO, DETAIL, UNDER, [], [SNAP | {'31': 'C0.84'}])
    assert run(QUOTE, '') == 0
    data = json.loads(capsys.readouterr().out)
    assert data['last'] == 'C0.84'
    assert 'warning' in data
    api.reply(STATUS, INFO, DETAIL, UNDER, [SNAP | {'conid': 410}])
    assert run(QUOTE, '') != 0


def test_broker_pacing(monkeypatch: pytest.MonkeyPatch) -> None:
    wait = AsyncMock()
    monkeypatch.setattr(asyncio, 'sleep', wait)

    async def exercise() -> None:
        async with create_exchange('forecastex', product='prediction') as exchange:
            pool = exchange.pool
            assert pool
            await pool.pace('/v1/api/portfolio/accounts')
            await pool.pace('/v1/api/forecast/category/tree')
            await pool.pace('/v1/api/portfolio/accounts')
            assert 0.0 < wait.await_args_list[1].args[0] <= 0.105
            assert 4.0 < wait.await_args_list[2].args[0] <= 5.01

    asyncio.run(exercise())


def test_portfolio_cooldown_is_local(monkeypatch: pytest.MonkeyPatch) -> None:
    blocked = asyncio.Event()
    release = asyncio.Event()

    async def delay(seconds: float) -> None:
        if seconds > 1:
            blocked.set()
            await release.wait()

    monkeypatch.setattr(asyncio, 'sleep', delay)

    async def exercise() -> None:
        async with create_exchange('forecastex', product='prediction') as exchange:
            pool = exchange.pool
            assert pool
            path = '/v1/api/portfolio/accounts'
            await pool.pace(path)
            async with asyncio.timeout(2):
                request = asyncio.create_task(pool.pace(path))
                await blocked.wait()
                await pool.pace('/v1/api/forecast/contract/details')
                assert not request.done()
                release.set()
                await request

    asyncio.run(exercise())
