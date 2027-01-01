"""Kalshi Predictions REST on the production read host."""

import re
from typing import TYPE_CHECKING

from votli.core.rest import Call, row, rows, text


if TYPE_CHECKING:
    from votli.core.values import Row


HOST = 'external-api-read.kalshi.com'
PATH = '/trade-api/v2'


def ticker(value: object) -> str:
    if not re.fullmatch(r'[a-zA-Z0-9][a-zA-Z0-9._+-]{0,254}', text(value)):
        raise ValueError('Invalid market or event ticker')
    return str(value)


def page(data: Row, name: str, limit: int, previous: str | None) -> tuple[list[Row], str | None]:
    records = rows(data.get(name))
    cursor = data.get('cursor')
    if (
        len(records) > limit
        or (cursor is not None and not isinstance(cursor, str))
        or (cursor and cursor == previous)
    ):
        raise ValueError('Invalid Kalshi page')
    return records, text(cursor) if cursor else None


def direction(item: Row, *, prefix: str = '') -> Row:
    outcome = text(item.get(prefix + 'outcome_side'))
    side = text(item.get(prefix + 'book_side'))
    if (outcome, side) not in (('yes', 'bid'), ('no', 'ask')):
        raise ValueError('Inconsistent Kalshi direction')
    return {prefix + 'outcome_side': outcome, prefix + 'book_side': side}


async def get(path: str, **query: object) -> Row:
    status, raw = await Call(PATH + path, query).send('https://' + HOST)
    data = row(raw)
    if status != 200 or data.get('error'):
        raise ValueError('Kalshi read failed')
    return data
