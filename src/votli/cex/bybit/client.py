"""Bybit V5 unified account. HMAC keys only."""

import hmac
import re
import time
from typing import TYPE_CHECKING

from votli.auth.profiles import credential
from votli.core.errors import RejectedError
from votli.core.rest import Call, row, rows
from votli.core.transport import Network


if TYPE_CHECKING:
    from votli.core.values import Row


HOST = 'api.bybit.com'
ORIGIN = 'https://' + HOST
NETWORK = Network(frozenset({HOST}), account='bybit')


class Client:
    def __init__(self) -> None:
        self.key, self.secret = credential('bybit')

    def sign(self, method: str, _path: str, query: str, body: bytes) -> dict[str, str]:
        stamp = str(time.time_ns() // 1_000_000)
        window = '5000'
        message = (stamp + self.key + window).encode() + (
            query.encode() if method == 'GET' else body
        )
        return {
            'X-BAPI-API-KEY': self.key,
            'X-BAPI-TIMESTAMP': stamp,
            'X-BAPI-RECV-WINDOW': window,
            'X-BAPI-SIGN': hmac.digest(self.secret.encode(), message, 'sha256').hex(),
        }

    async def get(self, path: str, **query: object) -> Row:
        return await get(Call('/v5/' + path, query), self)


async def get(call: Call, client: Client | None = None) -> Row:
    status, body = await call.send(ORIGIN, client.sign if client else None)
    data = row(body)
    code = data.get('retCode')
    if status != 200 or type(code) is not int or code != 0:
        raise RejectedError('Bybit query failed')
    return row(data.get('result'))


def category(symbol: str) -> str:
    if symbol.endswith(('-C-USDT', '-P-USDT')):
        return 'option'
    return 'inverse' if re.search('USD(?:[HMUZ][0-9]{2})?$', symbol) else 'linear'


def records(result: Row, expected: str = 'linear') -> list[Row]:
    if result.get('category', expected) != expected:
        raise ValueError('Unexpected Bybit category')
    return rows(result.get('list'))
