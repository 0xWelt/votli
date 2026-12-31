"""Bitget Classic v2 HMAC. Never mix UTA v3 or demo credentials."""

import base64
import hmac
import time

from votli.cex.rest import Call, credential, row
from votli.cex.runtime import RejectedError


ORIGIN = 'https://api.bitget.com'
PRODUCT = 'USDT-FUTURES'
PREFIX = '/api/v2/mix/'


class Client:
    def __init__(self) -> None:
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
        return await get(Call(PREFIX + path, {'productType': PRODUCT, **query}), self)


async def get(call: Call, client: Client | None = None) -> object:
    status, raw = await call.send(ORIGIN, client.sign if client else None)
    data = row(raw)
    if status != 200 or data.get('code') != '00000':
        raise RejectedError('Bitget request rejected')
    return data.get('data')
