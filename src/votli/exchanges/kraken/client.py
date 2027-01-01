"""Kraken Spot REST. Bind nonces to the exact serialized request body."""

import base64
import hashlib
import hmac
import time
from typing import TYPE_CHECKING

from votli.auth.profiles import credential
from votli.core.errors import RejectedError
from votli.core.rest import Call, row
from votli.core.transport import Network
from votli.products.receipts import Ack


if TYPE_CHECKING:
    from votli.core.values import Row


HOST = 'api.kraken.com'
ORIGIN = 'https://' + HOST
NETWORK = Network(frozenset({HOST}), account='kraken')


def failure(status: int, errors: object) -> Ack:
    if (
        status < 500
        and isinstance(errors, list)
        and len(errors) == 1
        and errors[0]
        in (
            'EOrder:Insufficient funds',
            'EOrder:Order minimum not met',
            'EOrder:Cost minimum not met',
            'EOrder:Tick size check failed',
            'EOrder:Invalid price',
            'EAPI:Invalid key',
            'EAPI:Invalid signature',
            'EAPI:Invalid nonce',
            'EGeneral:Permission denied',
        )
    ):
        return Ack('rejected', code=str(errors[0]))
    return Ack()


def result(status: int, raw: object) -> Row:
    reply = row(raw)
    if status != 200 or reply.get('error') != []:
        raise RejectedError('Kraken request failed')
    return row(reply.get('result'))


async def public(method: str, **params: object) -> Row:
    return result(*await Call('/0/public/' + method, params).send(ORIGIN))


class Client:
    def __init__(self) -> None:
        self.key, secret = credential('kraken')
        try:
            self.secret = base64.b64decode(secret, validate=True)
        except ValueError:
            raise ValueError('Invalid Kraken API secret') from None
        self.last = 0

    async def request(self, method: str, **params: object) -> tuple[int, Row]:
        nonce = self.last = max(self.last + 1, time.time_ns() // 1_000_000)

        def sign(_method: str, path: str, _query: str, body: bytes) -> dict[str, str]:
            digest = hashlib.sha256(str(nonce).encode() + body).digest()
            signature = hmac.digest(self.secret, path.encode() + digest, 'sha512')
            return {'API-Key': self.key, 'API-Sign': base64.b64encode(signature).decode()}

        call = Call('/0/private/' + method, method='POST', payload={'nonce': nonce, **params})
        status, data = await call.send(ORIGIN, sign)
        return status, row(data)

    async def get(self, method: str, **params: object) -> Row:
        return result(*await self.request(method, **params))
