"""Opinion Open API envelopes and native IDs."""

import re
from dataclasses import dataclass
from typing import TYPE_CHECKING

from votli.auth.profiles import credential
from votli.core.rest import Call, decimal_string, row, text


if TYPE_CHECKING:
    from votli.core.values import Row


HOST = 'openapi.opinion.trade'
ORIGIN = 'https://' + HOST
PREFIX = '/openapi'


def identifier(raw: object) -> str:
    value = decimal_string(raw)
    if not re.fullmatch('[1-9][0-9]{0,18}', value) or int(value) >= 1 << 63:
        raise ValueError('Expected a positive decimal Opinion ID')
    return value


def token(raw: object) -> str:
    value = text(raw)
    if not re.fullmatch('[1-9][0-9]{0,77}', value) or int(value) >= 1 << 256:
        raise ValueError('Expected a decimal outcome token ID')
    return value


def digest(raw: object) -> str:
    value = text(raw).removeprefix('0x')
    if not re.fullmatch('[0-9a-fA-F]{64}', value) or not int(value, 16):
        raise ValueError('Invalid question or condition ID')
    return value.lower()


def address(raw: object) -> str:
    value = text(raw)
    if not re.fullmatch('0x[0-9a-fA-F]{40}', value) or not int(value, 16):
        raise ValueError('Expected a nonzero EVM address')
    return value


def result(status: int, body: object) -> Row:
    data = row(body)
    code = data.get('errno')
    if status != 200 or type(code) is not int or code != 0:
        raise ValueError('Opinion request unsuccessful')
    return row(data.get('result'))


async def get(path: str, **query: object) -> Row:
    return result(*await Call(PREFIX + path, query).send(ORIGIN))


def page_info(data: Row, items: list[Row], page: int, limit: int) -> Row:
    total = data.get('total')
    if type(total) is not int or total < 0 or len(items) > limit or len(items) > total:
        raise ValueError('Invalid Opinion page')
    return {
        'page': page,
        'total': total,
        'nextPage': page + 1 if items and page * limit < total else None,
    }


@dataclass(frozen=True, repr=False)
class Session:
    key: str

    @classmethod
    def load(cls) -> Session:
        (key,) = credential('opinion')
        return cls(key)

    def headers(self, _method: str, _path: str, _query: str, _body: bytes) -> dict[str, str]:
        return {'apikey': self.key}

    async def get(self, path: str, **query: object) -> Row:
        return result(*await Call(PREFIX + path, query).send(ORIGIN, self.headers))
