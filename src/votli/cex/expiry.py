"""Validate a venue's delivery timestamp against the date or month encoded in its symbol."""

import re
import time
from datetime import UTC, date, datetime

from votli.core.values import epoch_ms


MONTHS = ('JAN', 'FEB', 'MAR', 'APR', 'MAY', 'JUN', 'JUL', 'AUG', 'SEP', 'OCT', 'NOV', 'DEC')
QUARTERS = 'HMUZ'


def calendar(code: str) -> date:
    if re.fullmatch('[0-9]{6}', code):
        return date(2000 + int(code[:2]), int(code[2:4]), int(code[4:]))
    if re.fullmatch('[0-9]{1,2}[A-Z]{3}[0-9]{2}', code):
        return date(2000 + int(code[-2:]), MONTHS.index(code[-5:-2]) + 1, int(code[:-5]))
    raise ValueError('Expected a dated instrument code')


def active(value: object) -> int:
    stamp = epoch_ms(value)
    if stamp <= time.time_ns() // 1_000_000:
        raise ValueError('Instrument has expired')
    return stamp


def expiry(value: object, code: str) -> int:
    stamp = active(value)
    day = datetime.fromtimestamp(stamp // 1000, UTC).date()
    if re.fullmatch('[HMUZ][0-9]{2}', code):
        matches = day.year == 2000 + int(code[1:]) and day.month == 3 * (
            1 + QUARTERS.index(code[0])
        )
    else:
        matches = day == calendar(code)
    if not matches:
        raise ValueError('Expiry and instrument code disagree')
    return stamp
