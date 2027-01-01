"""Coinbase Advanced Trade. Sign one HTTP request per short-lived CDP JWT."""

import secrets
import time
from typing import TYPE_CHECKING

from votli.auth.profiles import credential
from votli.core.errors import RejectedError
from votli.core.rest import Call, row
from votli.core.transport import Network


if TYPE_CHECKING:
    from votli.core.values import Row


HOST = 'api.coinbase.com'
ORIGIN = 'https://' + HOST
NETWORK = Network(frozenset({HOST}), account='coinbase')
PATH = '/api/v3/brokerage/'


def success(status: int, raw: object) -> Row:
    data = row(raw)
    if status != 200 or data.get('error') or data.get('errors'):
        raise RejectedError('Coinbase request failed')
    return data


async def public(path: str, **params: object) -> Row:
    return success(*await Call(PATH + 'market/' + path, params).send(ORIGIN))


class Client:
    def __init__(self) -> None:
        from cryptography.exceptions import UnsupportedAlgorithm
        from cryptography.hazmat.primitives.asymmetric.ec import SECP256R1, EllipticCurvePrivateKey
        from cryptography.hazmat.primitives.serialization import load_pem_private_key

        self.name, secret = credential('coinbase')
        try:
            key = load_pem_private_key(secret.replace('\\n', '\n').encode(), password=None)
            if not isinstance(key, EllipticCurvePrivateKey) or not isinstance(key.curve, SECP256R1):
                raise TypeError('Wrong curve')
        except ValueError, TypeError, UnsupportedAlgorithm:
            raise ValueError('Invalid Coinbase CDP ECDSA key') from None
        self.key = key

    def sign(self, method: str, path: str, _query: str, _body: bytes) -> dict[str, str]:
        import jwt

        now = int(time.time())
        try:
            token = jwt.encode(
                {
                    'iss': 'cdp',
                    'sub': self.name,
                    'nbf': now,
                    'exp': now + 120,
                    'uri': f'{method} {HOST}{path}',
                },
                self.key,
                algorithm='ES256',
                headers={'kid': self.name, 'nonce': secrets.token_hex()},
            )
        except jwt.PyJWTError:
            raise ValueError('Coinbase signing failed') from None
        return {'Authorization': 'Bearer ' + token}

    async def get(self, path: str, **params: object) -> Row:
        return success(*await Call(PATH + path, params).send(ORIGIN, self.sign))

    async def post(self, path: str, payload: Row) -> tuple[int, Row]:
        status, raw = await Call(PATH + path, method='POST', payload=payload).send(
            ORIGIN, self.sign
        )
        return status, row(raw)
