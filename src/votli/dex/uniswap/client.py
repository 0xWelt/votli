"""Keyed Trading API requests. Decimal protocol fields must survive a quote round trip."""

import json
from decimal import Decimal
from typing import TYPE_CHECKING
from urllib.parse import urlencode

from votli.auth.profiles import credential
from votli.core import transport
from votli.core.rest import decode, row, text


if TYPE_CHECKING:
    from votli.core.values import Row


HOST = 'trade-api.gateway.uniswap.org'
ROUTER = '2.1.2'


def encode(value: object) -> str:
    if isinstance(value, Decimal):
        if not value.is_finite():
            raise ValueError('Invalid decimal')
        return str(value)
    if isinstance(value, dict):
        return '{' + ','.join(json.dumps(k) + ':' + encode(v) for k, v in row(value).items()) + '}'
    if isinstance(value, list):
        return '[' + ','.join(map(encode, value)) + ']'
    return json.dumps(value, ensure_ascii=True, allow_nan=False)


async def request(path: str, *, query: Row | None = None, body: Row | None = None) -> Row:
    (key,) = credential('uniswap')
    headers = {'Accept': 'application/json', 'x-api-key': key}
    if path in ('quote', 'swap', 'check_approval'):
        headers['x-permit2-disabled'] = 'true'
    if path in ('quote', 'swap'):
        headers['x-universal-router-version'] = ROUTER
    url = 'https://' + HOST + '/v1/' + path
    if query:
        url += '?' + urlencode(query)
    if body is not None:
        headers['Content-Type'] = 'application/json'
    response = await transport.send(
        'GET' if body is None else 'POST',
        url,
        headers,
        b'' if body is None else encode(body).encode(),
    )
    if response.status != 200:
        raise ValueError(f'Uniswap Trading API failed (HTTP {response.status})')
    data = row(decode(response.content))
    text(data.get('requestId'))
    return data
