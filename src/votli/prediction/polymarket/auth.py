"""Private CLOB REST requests use the account's L2 key, never a wallet secret."""

import base64
import hmac
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING

from votli.auth.profiles import credential
from votli.core.rest import row
from votli.prediction.polymarket.client import CLOB


if TYPE_CHECKING:
    from votli.core.rest import Call
    from votli.core.values import Row


@dataclass(frozen=True, repr=False)
class Session:
    signer: str
    key: str
    secret: str
    passphrase: str

    @classmethod
    def load(cls, signer: str) -> Session:
        key, secret, phrase = credential('polymarket')
        return cls(signer, key, secret, phrase)

    def sign(self, method: str, path: str, _query: str, body: bytes) -> dict[str, str]:
        stamp = str(int(time.time()))
        material = (stamp + method + path).encode() + body
        secret = base64.b64decode(self.secret, altchars=b'-_', validate=True)
        if not secret:
            raise ValueError('Empty L2 secret')
        return {
            'POLY_ADDRESS': self.signer,
            'POLY_TIMESTAMP': stamp,
            'POLY_API_KEY': self.key,
            'POLY_PASSPHRASE': self.passphrase,
            'POLY_SIGNATURE': base64.urlsafe_b64encode(
                hmac.digest(secret, material, 'sha256')
            ).decode(),
        }

    async def send(self, call: Call) -> tuple[int, object]:
        return await call.send('https://' + CLOB, self.sign)

    async def read(self, call: Call) -> Row:
        status, body = await self.send(call)
        data = row(body)
        if status != 200 or data.get('error'):
            raise ValueError('CLOB read failed')
        return data
