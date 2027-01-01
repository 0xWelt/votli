"""Public Kalshi operating hours and offset-aware maintenance."""

import asyncio
import json

import pytest

from votli import create_exchange
from votli.exchanges.kalshi.schedule import DAYS

from tests.fixtures.kalshi import PREFIX, connect
from tests.helpers import run


CMD = PREFIX + 'market get-trading-schedule'
START = '2026-01-01T00:00:00Z'
END = '2027-01-01T00:00:00Z'
BREAK = {'start_datetime': '2026-03-08T01:55:00-05:00', 'end_datetime': '2026-03-08T03:15:00-04:00'}
SESSION = {'open_time': '00:00', 'close_time': '00:00'}
WEEK = {
    'start_time': START,
    'end_time': END,
    **{day: [SESSION] for day in DAYS},
    'tuesday': [SESSION | {'close_time': '03:00'}, SESSION | {'open_time': '05:00'}],
    'saturday': [],
}


def test_public_hours(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    api = connect(monkeypatch)
    api.reply(
        {'schedule': {'standard_hours': [WEEK | {'extra': 'omit'}], 'maintenance_windows': [BREAK]}}
    )
    assert run(CMD, '') == 0
    result = json.loads(capsys.readouterr().out)
    assert result['standardHoursTimeZone'] == 'America/New_York'
    assert result['standardHours'] == [WEEK]
    assert result['maintenanceWindows'] == [BREAK]
    assert result['scope'] == 'exchange'
    assert 'isOpen' not in result
    assert api.calls[0][1].endswith('/trade-api/v2/exchange/schedule')


def test_empty_calendar(monkeypatch: pytest.MonkeyPatch) -> None:
    api = connect(monkeypatch)
    api.reply({'schedule': {'standard_hours': [], 'maintenance_windows': []}})

    async def read() -> None:
        async with create_exchange('kalshi', product='prediction') as venue:
            result = await venue.market.get_trading_schedule()
            assert result.final['standardHours'] == []
            assert result.final['maintenanceWindows'] == []

    asyncio.run(read())


@pytest.mark.parametrize(
    'patch',
    [
        {'standard_hours': [WEEK | {'start_time': END}]},
        {'standard_hours': [WEEK | {'saturday': None}]},
        {'standard_hours': [WEEK | {'monday': [{'open_time': '25:00', 'close_time': '12:00'}]}]},
        {'maintenance_windows': [BREAK | {'start_datetime': START[:-1]}]},
        {'maintenance_windows': [BREAK | {'end_datetime': START}]},
    ],
)
def test_bad_calendar(monkeypatch: pytest.MonkeyPatch, patch: dict[str, object]) -> None:
    api = connect(monkeypatch)
    api.reply({'schedule': {'standard_hours': [WEEK], 'maintenance_windows': []} | patch})
    assert run(CMD, '') == 1
