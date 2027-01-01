"""Direct account authentication for Kalshi Predictions REST."""

import base64
import time
from typing import TYPE_CHECKING

from cryptography.exceptions import UnsupportedAlgorithm
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ed25519, padding, rsa

from votli.auth.profiles import credential
from votli.core.rest import Call, row
from votli.prediction.kalshi.client import HOST, PATH


if TYPE_CHECKING:
    from votli.core.values import Row


class Session:
    def __init__(self) -> None:
        self.key_id, secret = credential('kalshi')
        try:
            key = serialization.load_pem_private_key(
                secret.replace('\\n', '\n').encode(), password=None
            )
        except ValueError, TypeError, UnsupportedAlgorithm:
            raise ValueError('Invalid Kalshi API signing key') from None
        if isinstance(key, ed25519.Ed25519PrivateKey):
            self.algorithm = 'ed25519'
        elif isinstance(key, rsa.RSAPrivateKey) and key.key_size == 2048:
            self.algorithm = 'rsa'
        else:
            raise ValueError('Expected an Ed25519 or RSA-2048 API key')
        self.key = key

    def sign(self, method: str, path: str, _query: str, _body: bytes) -> dict[str, str]:
        stamp = str(time.time_ns() // 1000000)
        material = (stamp + method + path).encode()
        if isinstance(self.key, ed25519.Ed25519PrivateKey):
            signed = self.key.sign(material)
        else:
            scheme = padding.PSS(
                mgf=padding.MGF1(hashes.SHA256()), salt_length=padding.PSS.DIGEST_LENGTH
            )
            signed = self.key.sign(material, scheme, hashes.SHA256())
        return {
            'KALSHI-ACCESS-KEY': self.key_id,
            'KALSHI-ACCESS-TIMESTAMP': stamp,
            'KALSHI-ACCESS-SIGNATURE': base64.b64encode(signed).decode(),
        }

    async def fetch(self, path: str, **query: object) -> tuple[int, object]:
        return await Call(PATH + path, query).send('https://' + HOST, self.sign)

    async def get(self, path: str, **query: object) -> Row:
        code, body = await self.fetch(path, **query)
        data = row(body)
        if code != 200 or data.get('error'):
            raise ValueError('Kalshi account read failed')
        return data
