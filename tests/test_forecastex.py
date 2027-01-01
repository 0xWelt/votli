"""Synthetic IBKR sessions only. Never start a session or reuse another product."""

import asyncio
import json
import sys
from typing import TYPE_CHECKING

import pytest

from votli import create_exchange
from votli.core import transport

from tests.helpers import run
from tests.rest_helpers import Wire


if TYPE_CHECKING:
    from votli.core.values import Row


PREFIX = '--venue forecastex --product prediction '
MARKET = PREFIX + 'market '
KEY = ' --symbol 409'
EVENT = ' --event-id 206'
PARENT: Row = {
    'name': 'Regional Weather',
    'symbol': 'RWT',
    'exchange': 'FORECASTX',
    'conid': 206,
    'product_conid': 217,
}
TREE: Row = {
    'categories': {'a12': {'name': 'Winter', 'markets': [PARENT, PARENT | {'exchange': 'CME'}]}}
}
DETAIL: Row = {
    'conid_yes': 409,
    'conid_no': 410,
    'side': 'Y',
    'strike': 2,
    'strike_label': 'Cold',
    'expiration': '20301218',
    'exchange': 'FORECASTX',
    'symbol': 'RWT',
    'underlying_conid': 206,
    'measured_period': 'Dec30',
    'question': 'Will it freeze in December?',
    'market_name': 'Regional Weather',
}
CONTRACT: Row = {
    'conid': 409,
    'side': 'Y',
    'strike': 2,
    'strike_label': 'Cold',
    'expiration': '20301218',
    'underlying_conid': 206,
}
EVENT_DATA: Row = {
    'symbol': 'RWT',
    'exchange': 'FORECASTX',
    'market_name': 'Regional Weather',
    'contracts': [CONTRACT, CONTRACT | {'conid': 410, 'side': 'N'}],
}
RULES: Row = {
    'product_code': 'RWT',
    'market_name': 'Regional Weather',
    'measured_period': 'Dec30',
    'threshold': 'Cold',
    'asset_class': 'OPT',
    'price_increment': '$0.01',
    'payout': '$1.00',
    'last_trade_time': 1923840000,
    'payout_time': 1923850000,
    'source_agency': 'Bureau',
}
SCHEDULE: Row = {
    'timezone': 'US/Central',
    'trading_schedules': [
        {'day_of_week': 'Friday', 'trading_times': [{'open': '12:00 AM', 'close': '4:15 PM'}]}
    ],
}


def connect(monkeypatch: pytest.MonkeyPatch) -> Wire:
    return Wire(monkeypatch, 'forecastex', 'api.ibkr.com')


def login(monkeypatch: pytest.MonkeyPatch) -> Wire:
    api = connect(monkeypatch)
    api.login()
    return api


@pytest.fixture
def api(monkeypatch: pytest.MonkeyPatch) -> Wire:
    return login(monkeypatch)


def test_credential_boundary(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    api = connect(monkeypatch)
    assert run(PREFIX + 'capabilities', '') == 0
    data = json.loads(capsys.readouterr().out)['venues']['forecastex']
    assert data['authentication'] == 'ibkr_sso_bearer'
    assert data['commands']['market']['get-instrument']['access'] == 'private_read'
    assert not data['commands']['market']['get-resolution']['supported']
    assert run(MARKET + 'get-events', '') != 0
    assert not api.calls
    api.login()
    api.reply(transport.Response(401, b'{"error":"fake-key"}'), {'error': 'fake-key'})
    for _ in range(2):
        assert run(MARKET + 'get-events', '') != 0
    out = capsys.readouterr()
    assert 'fake-key' not in out.out + out.err
    assert len(api.calls) == 2


def test_discovery(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    api.reply(TREE, EVENT_DATA, EVENT_DATA)
    assert run(MARKET + 'get-events', '') == 0
    data = json.loads(capsys.readouterr().out)['data']
    assert len(data) == 1
    assert data[0]['eventId'] == '206'
    assert data[0]['categoryId'] == 'a12'
    assert run(MARKET + 'get-event' + EVENT, '') == 0
    assert [d['symbol'] for d in json.loads(capsys.readouterr().out)['data']] == ['409', '410']
    assert api.params() == {'underlyingConid': ['206'], 'exchange': ['FORECASTX']}
    assert run(MARKET + 'get-instruments' + EVENT + ' --side N --expiration 20301218', '') == 0
    data = json.loads(capsys.readouterr().out)['data']
    assert len(data) == 1
    assert data[0]['symbol'] == '410'
    assert all(
        method == 'GET'
        and url.startswith('https://api.ibkr.com/v1/api/forecast/')
        and 'fake-key' not in url
        and h['Authorization'] == 'Bearer fake-key'
        for method, url, h, _ in api.calls
    )


def test_no_is_a_different_contract(api: Wire, monkeypatch: pytest.MonkeyPatch) -> None:
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        monkeypatch.setattr(stream, 'isatty', lambda: True)
    api.reply(DETAIL | {'side': 'N'})

    async def inspect() -> None:
        async with create_exchange('forecastex', product='prediction') as exchange:
            spec = await exchange.market.get_instrument('410')
            assert spec.side == 'N'
            assert spec.select('410').label == 'NO'
            assert spec.select('409').label == 'YES'
            assert spec.strike_label == 'Cold'
            assert spec.event_id == '206'

    asyncio.run(inspect())
    assert api.params() == {'conid': ['410']}


def test_rules(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    api.reply(DETAIL, RULES, DETAIL, SCHEDULE)
    assert run(MARKET + 'get-contract-rules' + KEY, '') == 0
    info = json.loads(capsys.readouterr().out)
    assert info['last_trade_time'] == RULES['last_trade_time']
    assert 'resolved' not in info
    assert run(MARKET + 'get-trading-schedule' + KEY, '') == 0
    schedule = json.loads(capsys.readouterr().out)
    assert schedule['timezone'] == 'US/Central'
    assert schedule['days'][0]['hours'][0]['close'] == '4:15 PM'
    assert api.calls[-1][1].endswith('/contract/schedules?conid=409')


@pytest.mark.parametrize(
    'change',
    [
        {'exchange': 'CME'},
        {'exchange': 'KALSHI'},
        {'conid_no': 409},
        {'side': 'N'},
        {'conid_yes': 407},
        {'underlying_conid': 409},
        {'expiration': '20301318'},
    ],
)
def test_reject_wrong_contract(api: Wire, change: Row) -> None:
    api.reply(DETAIL | change)
    assert run(MARKET + 'get-instrument' + KEY, '') != 0


def test_no_inference(api: Wire) -> None:
    assert run(MARKET + 'get-event --event-id ../99', '') != 0
    assert run(MARKET + 'get-instrument --symbol -1', '') != 0
    assert not api.calls
    api.reply(
        EVENT_DATA | {'contracts': [CONTRACT, CONTRACT]},
        EVENT_DATA | {'exchange': 'CME'},
        DETAIL,
        RULES | {'product_code': 'OTHER'},
        DETAIL,
        RULES | {'last_trade_time': 1923840000000},
    )
    for _ in range(2):
        assert run(MARKET + 'get-event' + EVENT, '') != 0
    for _ in range(2):
        assert run(MARKET + 'get-contract-rules' + KEY, '') != 0
    assert not api.queue


def test_python_read_requires_terminal(api: Wire, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys.stdout, 'isatty', lambda: False)

    async def inspect() -> None:
        async with create_exchange('forecastex', product='prediction') as exchange:
            with pytest.raises(ValueError, match='交互终端'):
                await exchange.market.get_instrument('409')

    asyncio.run(inspect())
    assert not api.calls
