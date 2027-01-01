"""Read-only production Indexer transport and field validation."""

import re
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

from votli.core.rest import Call, text


if TYPE_CHECKING:
    from votli.core.values import Row


HOST = 'indexer.dydx.trade'


async def get(path: str, params: Row | None = None) -> object:
    code, raw = await Call('/v4/' + path, params or {}).send('https://' + HOST)
    if code != 200:
        raise ValueError('dYdX Indexer query failed')
    return raw


def iso(stamp: int) -> str:
    moment = datetime(1970, 1, 1, tzinfo=UTC) + timedelta(milliseconds=stamp)
    return moment.isoformat(timespec='milliseconds').replace('+00:00', 'Z')


def epoch(value: object) -> int:
    stamp = datetime.fromisoformat(text(value))
    if stamp.tzinfo is None or stamp.utcoffset() != timedelta():
        raise ValueError('Expected a UTC Indexer timestamp')
    return (stamp - datetime(1970, 1, 1, tzinfo=UTC)) // timedelta(milliseconds=1)


def uint(value: object, bits: int = 32) -> int:
    if (
        type(value) not in (str, int)
        or not re.fullmatch(r'0|[1-9][0-9]{0,19}', str(value))
        or int(str(value)) >= 1 << bits
    ):
        raise ValueError('Expected a native unsigned integer')
    return int(str(value))


def amount(value: object, *, signed: bool = False) -> str:
    raw = text(value)
    if not re.fullmatch(r'[0-9]{1,36}(?:\.[0-9]{1,36})?', raw.removeprefix('-') if signed else raw):
        raise ValueError('Invalid native decimal')
    return raw
