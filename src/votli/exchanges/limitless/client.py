"""Limitless public requests and stable native identifier checks."""

import re
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

from votli.core.rest import Call, decimal_string, row, text


if TYPE_CHECKING:
    from votli.core.values import Row


HOST = 'api.limitless.exchange'
ORIGIN = 'https://' + HOST


def slug(raw: object) -> str:
    value = text(raw)
    if not re.fullmatch('[a-zA-Z0-9][a-zA-Z0-9_.-]{0,511}', value):
        raise ValueError('Invalid Limitless market slug')
    return value


def address(raw: object) -> str:
    value = text(raw)
    if not re.fullmatch('0x[a-fA-F0-9]{40}', value) or not int(value, 16):
        raise ValueError('Invalid venue contract address')
    return value


def uint(raw: object) -> str:
    value = decimal_string(raw)
    if not re.fullmatch('0|[1-9][0-9]{0,77}', value) or int(value) >= 1 << 256:
        raise ValueError('Expected a raw unsigned amount')
    return value


def milliseconds(raw: object) -> int:
    dt = datetime.fromisoformat(text(raw))
    if dt.tzinfo is None:
        raise ValueError('Missing UTC offset')
    return (dt - datetime(1970, 1, 1, tzinfo=UTC)) // timedelta(milliseconds=1)


async def get(path: str, **query: object) -> Row:
    status, body = await Call('/markets/' + path, query).send(ORIGIN)
    result = row(body)
    if status != 200 or result.get('error'):
        raise ValueError('Limitless market unavailable')
    return result
