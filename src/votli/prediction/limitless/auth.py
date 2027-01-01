"""HMAC only. No session cookies, wallet keys or delegated profile headers."""

import base64
import hmac
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING

from votli.auth.profiles import credential
from votli.core.rest import Call, one, row, rows
from votli.prediction.limitless.client import ORIGIN, address


if TYPE_CHECKING:
    from votli.core.values import Row


@dataclass(frozen=True, repr=False)
class Session:
    token: str
    secret: str

    @classmethod
    def load(cls) -> Session:
        token, secret = credential('limitless')
        return cls(token, secret)

    def sign(self, method: str, path: str, query: str, body: bytes) -> dict[str, str]:
        stamp = datetime.now(UTC).isoformat(timespec='milliseconds').replace('+00:00', 'Z')
        target = path + ('?' + query if query else '')
        material = f'{stamp}\n{method}\n{target}\n'.encode() + body
        key = base64.b64decode(self.secret, validate=True)
        if not key:
            raise ValueError('Invalid token secret')
        return {
            'lmts-api-key': self.token,
            'lmts-timestamp': stamp,
            'lmts-signature': base64.b64encode(hmac.digest(key, material, 'sha256')).decode(),
        }

    async def send(self, call: Call) -> tuple[int, object]:
        return await call.send(ORIGIN, self.sign)

    async def read(self, call: Call) -> object:
        code, data = await self.send(call)
        if code != 200 or (isinstance(data, dict) and data.get('error')):
            raise ValueError('Limitless request failed')
        return data

    async def profile(self) -> Row:
        raw = row(await self.read(Call('/profiles/me')))
        key = raw.get('id')
        if type(key) is not int or key <= 0:
            raise ValueError('Invalid trading profile')
        mode = raw.get('tradeWalletOption')
        fee = raw.get('effectiveFeeRateBps')
        if mode not in ('eoa', 'smartWallet', None) or (
            fee is not None and (type(fee) is not int or not 0 <= fee <= 10000)
        ):
            raise ValueError('Invalid profile settings')
        return {
            'profileId': key,
            'account': address(raw.get('account')),
            'mode': mode,
            'feeRateBps': fee,
        }

    async def scopes(self) -> list[str] | None:
        code, raw = await self.send(Call('/auth/api-tokens'))
        if code == 403:
            return None
        if code != 200:
            raise ValueError('Cannot inspect API token')
        entry = one([v for v in rows(raw) if v.get('tokenId') == self.token])
        scopes = entry.get('scopes')
        if not isinstance(scopes, list) or not all(isinstance(v, str) and v for v in scopes):
            raise ValueError('Invalid scope response')
        return scopes
