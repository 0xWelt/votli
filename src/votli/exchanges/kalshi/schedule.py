"""Exchange calendar. Keep recurring Eastern hours separate from absolute time ranges."""

import re
from datetime import datetime
from typing import TYPE_CHECKING

from votli.core import models as m
from votli.core.rest import row, rows, text
from votli.exchanges.kalshi.client import get


if TYPE_CHECKING:
    from votli.core.values import Row


DAYS = ('monday', 'tuesday', 'wednesday', 'thursday', 'friday', 'saturday', 'sunday')


class GetTradingSchedule(m.Request):
    """List exchange hours and maintenance windows independent of a single market."""


def period(raw: Row, start: str, end: str) -> Row:
    first, last = text(raw.get(start)), text(raw.get(end))
    lo, hi = datetime.fromisoformat(first), datetime.fromisoformat(last)
    if lo.tzinfo is None or hi.tzinfo is None or lo >= hi:
        raise ValueError('Expected an increasing schedule interval with offsets')
    return {start: first, end: last}


def session(raw: Row) -> Row:
    result: Row = {}
    for key in ('open_time', 'close_time'):
        value = text(raw.get(key))
        if not re.fullmatch(r'(?:[01][0-9]|2[0-3]):[0-5][0-9]', value):
            raise ValueError('Invalid Eastern session time')
        result[key] = value
    return result


async def schedule() -> Row:
    data = row((await get('/exchange/schedule')).get('schedule'))
    weeks = []
    for entry in rows(data.get('standard_hours')):
        week = period(entry, 'start_time', 'end_time')
        for day in DAYS:
            week[day] = [session(s) for s in rows(entry.get(day))]
        weeks.append(week)
    return {
        'scope': 'exchange',
        'source': '/exchange/schedule',
        'standardHoursTimeZone': 'America/New_York',
        'standardHours': weeks,
        'maintenanceWindows': [
            period(w, 'start_datetime', 'end_datetime')
            for w in rows(data.get('maintenance_windows'))
        ],
        'warning': 'Check market close time, trading status and any pause separately.',
    }
