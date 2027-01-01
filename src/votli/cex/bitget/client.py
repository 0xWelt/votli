"""Bitget Classic v2 HMAC. Never mix UTA v3 or demo credentials."""

import base64
import hmac
import time

from votli.auth.profiles import credential
from votli.core.errors import RejectedError
from votli.core.rest import Call, row
from votli.core.transport import Network


HOST = 'api.bitget.com'
ORIGIN = 'https://' + HOST
NETWORK = Network(frozenset({HOST}), account='bitget')
PRODUCT = 'USDT-FUTURES'
PREFIX = '/api/v2/mix/'


def currency(symbol: str) -> str:
    return 'USDC' if symbol.endswith('PERP') else 'USDT'


def product_type(symbol: str) -> str:
    return currency(symbol) + '-FUTURES'


class Client:
    def __init__(self, settle: str = 'USDT') -> None:
        self.settle = settle
        self.key, self.secret, self.passphrase = credential('bitget')

    def sign(self, method: str, path: str, query: str, body: bytes) -> dict[str, str]:
        stamp = str(time.time_ns() // 1_000_000)
        message = (stamp + method + path + ('?' + query if query else '')).encode() + body
        signature = base64.b64encode(hmac.digest(self.secret.encode(), message, 'sha256')).decode()
        return {
            'ACCESS-KEY': self.key,
            'ACCESS-SIGN': signature,
            'ACCESS-TIMESTAMP': stamp,
            'ACCESS-PASSPHRASE': self.passphrase,
        }

    async def get(self, path: str, **query: object) -> object:
        return await get(
            Call(PREFIX + path, {'productType': self.settle + '-FUTURES', **query}), self
        )


async def get(call: Call, client: Client | None = None) -> object:
    status, raw = await call.send(ORIGIN, client.sign if client else None)
    data = row(raw)
    if status != 200 or data.get('code') != '00000':
        raise RejectedError('Bitget request rejected')
    return data.get('data')
