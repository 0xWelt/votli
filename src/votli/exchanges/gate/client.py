"""Gate v4 authentication and decimal contract size negotiation."""

import hashlib
import hmac
import re
import time
from urllib.parse import unquote_plus

from votli.auth.profiles import credential
from votli.core.errors import RejectedError
from votli.core.rest import Call
from votli.core.transport import Network


HOST = 'api.gateio.ws'
ORIGIN = 'https://' + HOST
NETWORK = Network(frozenset({HOST}), account='gate')
PREFIX = '/api/v4/futures/usdt/'
BTC_PREFIX = '/api/v4/futures/btc/'
DELIVERY = '/api/v4/delivery/usdt/'
OPTIONS = '/api/v4/options/'
DECIMAL = {'X-Gate-Size-Decimal': '1'}


def prefix(symbol: str) -> str:
    if '_USDT_' in symbol:
        return DELIVERY
    return BTC_PREFIX if symbol == 'BTC_USD' else PREFIX


def client_id(value: str) -> str:
    if not re.fullmatch(r't-[a-zA-Z0-9_.-]{1,28}', value):
        raise ValueError('Invalid Gate order text')
    return value


class Client:
    def __init__(self, *, inverse: bool = False, delivery: bool = False) -> None:
        self.prefix = DELIVERY if delivery else BTC_PREFIX if inverse else PREFIX
        self.currency = 'BTC' if inverse else 'USDT'
        self.key, self.secret = credential('gate')

    def sign(self, method: str, path: str, query: str, body: bytes) -> dict[str, str]:
        stamp = str(time.time_ns() // 1_000_000_000)
        message = '\n'.join(
            (method, path, unquote_plus(query), hashlib.sha512(body).hexdigest(), stamp)
        )
        return {
            **(DECIMAL if path.startswith((PREFIX, BTC_PREFIX)) else {}),
            'KEY': self.key,
            'Timestamp': stamp,
            'SIGN': hmac.digest(self.secret.encode(), message.encode(), 'sha512').hex(),
        }

    async def get(self, path: str, **query: object) -> object:
        return await get(Call(self.prefix + path, query), self)


class OptionClient(Client):
    def __init__(self) -> None:
        super().__init__()
        self.prefix = OPTIONS


async def get(call: Call, client: Client | None = None) -> object:
    headers = DECIMAL if call.path.startswith((PREFIX, BTC_PREFIX)) else {}
    status, data = await call.send(ORIGIN, client.sign if client else lambda *_: headers)
    if status != 200 or (isinstance(data, dict) and 'label' in data):
        raise RejectedError('Gate request rejected')
    return data
