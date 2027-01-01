"""Shared wire encoding and validation for native REST endpoints."""

import json
import re
from dataclasses import dataclass, field
from decimal import Decimal
from typing import TYPE_CHECKING
from urllib.parse import urlencode

from votli.core import transport


if TYPE_CHECKING:
    from collections.abc import Callable

    from votli.core.values import Row


def row(value: object) -> Row:
    if not isinstance(value, dict) or not all(isinstance(key, str) for key in value):
        raise ValueError('Expected an exchange object')
    return value


def rows(value: object) -> list[Row]:
    if type(value) is not list:
        raise ValueError('Expected an exchange list')
    return [row(v) for v in value]


def one(values: list[Row]) -> Row:
    if len(values) != 1:
        raise ValueError('Expected one matching exchange record')
    return values[0]


def text(value: object) -> str:
    if not isinstance(value, str) or not value:
        raise ValueError('Missing exchange field')
    return value


def signed_metric(value: object) -> str | None:
    """Preserve signed measurements beyond the precision of an order price."""
    if value is None or value == '':
        return None
    raw = text(value)
    if not re.fullmatch(r'-?[0-9]{1,40}(?:[.][0-9]{1,64})?', raw):
        raise ValueError('Invalid signed metric')
    return raw


def identifier(value: str) -> str:
    if not re.fullmatch(r'[A-Za-z0-9_-]{1,36}', value):
        raise ValueError('Invalid order reference')
    return value


def unique(pairs: list[tuple[str, object]]) -> Row:
    data = dict(pairs)
    if len(data) != len(pairs):
        raise ValueError('Duplicate response key')
    return data


def invalid(_value: str) -> None:
    raise ValueError('Non-finite response value')


def json_body(value: object) -> str:
    """Encode native numeric fields exactly, without a float round trip."""
    if isinstance(value, Decimal):
        return decimal_string(value)
    if isinstance(value, (list, tuple)):
        return '[' + ','.join(json_body(item) for item in value) + ']'
    if isinstance(value, dict) and any(
        isinstance(v, (Decimal, dict, list, tuple)) for v in value.values()
    ):
        pairs = (json.dumps(k) + ':' + json_body(v) for k, v in row(value).items())
        return '{' + ','.join(pairs) + '}'
    return json.dumps(value, ensure_ascii=True, separators=(',', ':'), allow_nan=False)


@dataclass(frozen=True)
class Call:
    path: str
    query: Row | tuple[tuple[str, str], ...] = field(default_factory=dict)
    method: str = 'GET'
    payload: object = None

    async def send(
        self, origin: str, sign: Callable[[str, str, str, bytes], dict[str, str]] | None = None
    ) -> tuple[int, object]:
        query = urlencode(self.query)
        body = b'' if self.payload is None else json_body(self.payload).encode()
        headers = {'Accept': 'application/json'}
        if body:
            headers['Content-Type'] = 'application/json'
        if sign is not None:
            headers.update(sign(self.method, self.path, query, body))
        url = origin + self.path + ('?' + query if query else '')
        reply = await transport.send(self.method, url, headers, body)
        return reply.status, decode(reply.content)


def decode(content: bytes) -> object:
    try:
        return json.loads(
            content, object_pairs_hook=unique, parse_float=Decimal, parse_constant=invalid
        )
    except (ValueError, RecursionError) as exc:
        raise ValueError('Invalid exchange response') from exc


def fields(record: Row, names: str) -> Row:
    """Keep scalar fields only. Never pass through arbitrary private responses."""
    return {
        key: str(value) if isinstance(value, Decimal) else value
        for key in names.split()
        if (value := record.get(key)) is not None and isinstance(value, (str, int, Decimal))
    }


def recent_limit(limit: int, maximum: int) -> int:
    if not 1 <= limit <= maximum:
        raise ValueError(f'Limit must be between 1 and {maximum}')
    return limit


def decimal_string(value: object) -> str:
    """Render a native JSON decimal without passing through a binary float."""
    if isinstance(value, Decimal):
        if not value.is_finite() or value.adjusted() > 32 or int(value.as_tuple().exponent) < -32:
            raise ValueError('Invalid exchange decimal')
        return format(value, 'f')
    if type(value) is int:
        return str(value)
    return text(value)
