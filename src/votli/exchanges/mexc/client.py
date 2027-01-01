"""MEXC spot signs a query string. Contract V1 signs key, timestamp and parameters."""

import hmac
import json
import time
from decimal import Decimal
from typing import TYPE_CHECKING
from urllib.parse import urlencode

from votli.auth.profiles import credential
from votli.core import transport
from votli.core.errors import RejectedError
from votli.core.rest import invalid, json_body, row, unique
from votli.core.transport import Network
from votli.products.receipts import Ack


if TYPE_CHECKING:
    from votli.core.values import Row


HOST = 'api.mexc.com'
ORIGIN = 'https://' + HOST
NETWORK = Network(frozenset({HOST}), account='mexc')
CONTRACT = '/api/v1/contract/'
SPOT = '/api/v3/'
PRIVATE = '/api/v1/private/'


def rejection(raw: Row, status: int) -> Ack:
    code = raw.get('code')
    if (
        status < 500
        and raw.get('success') is False
        and code
        in (
            2001,
            2002,
            2003,
            2004,
            2005,
            2006,
            2007,
            2008,
            2009,
            2011,
            2015,
            2021,
            2022,
            2028,
            2029,
            2030,
        )
    ):
        return Ack('rejected', code=str(code))
    return Ack()


def decode(data: bytes) -> object:
    return json.loads(data, object_pairs_hook=unique, parse_float=Decimal, parse_constant=invalid)


def envelope(status: int, data: object) -> object:
    reply = row(data)
    if (
        status != 200
        or reply.get('success') is not True
        or type(reply.get('code')) is not int
        or reply['code'] != 0
    ):
        raise RejectedError('MEXC contract query rejected')
    return reply.get('data')


async def public(path: str, **params: object) -> object:
    if not path.startswith((CONTRACT, SPOT)):
        raise ValueError('Not a public MEXC path')
    url = ORIGIN + path + ('?' + urlencode(params) if params else '')
    res = await transport.send('GET', url, {})
    data = decode(res.content)
    if path.startswith(CONTRACT):
        return envelope(res.status, data)
    return spot_result(res.status, data)


def spot_result(status: int, data: object) -> object:
    if status != 200 or (isinstance(data, dict) and 'code' in data and data['code'] != 0):
        raise RejectedError('MEXC spot request failed')
    return data


class Client:
    def __init__(self) -> None:
        self.key, self.secret = credential('mexc')

    def signature(self, source: str) -> str:
        return hmac.digest(self.secret.encode(), source.encode(), 'sha256').hex()

    async def spot(self, path: str, method: str = 'GET', /, **params: object) -> tuple[int, object]:
        query = urlencode(params | {'timestamp': time.time_ns() // 1_000_000})
        url = ORIGIN + SPOT + path + '?' + query + '&signature=' + self.signature(query)
        res = await transport.send(method, url, {'X-MEXC-APIKEY': self.key})
        return res.status, decode(res.content)

    async def get(self, path: str, **params: object) -> object:
        return spot_result(*await self.spot(path, **params))

    async def contract(
        self, path: str, payload: object = None, **params: object
    ) -> tuple[int, object]:
        stamp = str(time.time_ns() // 1_000_000)
        query = urlencode(sorted(params.items()))
        body = '' if payload is None else json_body(payload)
        url = ORIGIN + PRIVATE + path + ('?' + query if query else '')
        headers = {
            'ApiKey': self.key,
            'Request-Time': stamp,
            'Content-Type': 'application/json',
            'Signature': self.signature(self.key + stamp + (body or query)),
        }
        res = await transport.send('POST' if body else 'GET', url, headers, body.encode())
        return res.status, decode(res.content)

    async def read(self, path: str, **params: object) -> object:
        return envelope(*await self.contract(path, **params))
