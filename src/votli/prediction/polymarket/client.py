"""Polymarket public API boundaries."""

import re
from typing import TYPE_CHECKING

from votli.core.rest import Call, row, text


if TYPE_CHECKING:
    from votli.core.values import Row


GAMMA = 'gamma-api.polymarket.com'
CLOB = 'clob.polymarket.com'


def gamma_id(value: object) -> str:
    if not re.fullmatch('[1-9][0-9]{0,19}', text(value)):
        raise ValueError('Invalid Gamma ID')
    return str(value)


def asset_id(value: object) -> str:
    if not re.fullmatch('[1-9][0-9]{0,77}', text(value)) or int(str(value)) >= 2**256:
        raise ValueError('Invalid outcome ID')
    return str(value)


def condition(value: object) -> str:
    if not re.fullmatch('0x[0-9a-fA-F]{64}', text(value)):
        raise ValueError('Invalid condition ID')
    return str(value).lower()


async def get(host: str, path: str, **query: object) -> Row:
    status, body = await Call(path, query).send('https://' + host)
    data = row(body)
    if status != 200 or data.get('error'):
        raise ValueError('Polymarket request failed')
    return data
