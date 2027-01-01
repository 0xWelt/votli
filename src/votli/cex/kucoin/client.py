"""KuCoin Classic REST. Only key versions with signed passphrases."""

import base64
import hmac
import time
from urllib.parse import unquote_plus

from votli.auth.profiles import credential
from votli.cex.common import order_id
from votli.cex.orders import Ack
from votli.core.errors import RejectedError
from votli.core.rest import Call, identifier, row, rows, text
from votli.core.transport import Network


FUTURES_HOST = 'api-futures.kucoin.com'
SPOT_HOST = 'api.kucoin.com'
FUTURES = 'https://' + FUTURES_HOST
SPOT = 'https://' + SPOT_HOST
SPOT_NETWORK = Network(frozenset({SPOT_HOST}), account='kucoin')
CONTRACT_NETWORK = Network(frozenset({SPOT_HOST, FUTURES_HOST}), account='kucoin')


def rejection(status: int, code: object) -> Ack:
    if status < 500 and code in (
        '400001',
        '400002',
        '400003',
        '400004',
        '400005',
        '400006',
        '400007',
        '400100',
    ):
        return Ack('rejected', code=str(code))
    return Ack()


def result(status: int, raw: object) -> object:
    data = row(raw)
    if status != 200 or data.get('code') != '200000' or data.get('data') is None:
        raise RejectedError('KuCoin request failed')
    return data['data']


async def public(path: str, *, spot: bool = False, **params: object) -> object:
    return result(*await Call(path, params).send(SPOT if spot else FUTURES))


class Client:
    def __init__(self, *, spot: bool = False) -> None:
        self.origin = SPOT if spot else FUTURES
        self.key, self.secret, self.passphrase, self.version = credential('kucoin')

    def digest(self, value: bytes) -> str:
        return base64.b64encode(hmac.digest(self.secret.encode(), value, 'sha256')).decode()

    def sign(self, method: str, path: str, query: str, body: bytes) -> dict[str, str]:
        stamp = str(time.time_ns() // 1_000_000)
        endpoint = path + ('?' + unquote_plus(query) if query else '')
        return {
            'KC-API-KEY': self.key,
            'KC-API-KEY-VERSION': self.version,
            'KC-API-TIMESTAMP': stamp,
            'KC-API-PASSPHRASE': self.digest(self.passphrase.encode()),
            'KC-API-SIGN': self.digest((stamp + method + endpoint).encode() + body),
        }

    async def get(self, path: str, **params: object) -> object:
        return result(*await Call(path, params).send(self.origin, self.sign))

    async def batch(self, call: Call, symbol: str, clients: list[str]) -> list[Ack]:
        if len(set(clients)) != len(clients):
            raise ValueError('Duplicate KuCoin client ID')
        status, raw = await call.send(self.origin, self.sign)
        reply = row(raw)
        if status != 200 or reply.get('code') != '200000':
            if reply.get('data'):
                return [Ack()] * len(clients)
            return [rejection(status, reply.get('code'))] * len(clients)
        by_client: dict[str, Ack] = {}
        for item in rows(reply.get('data')):
            client = text(item.get('clientOid'))
            if client not in clients or client in by_client or item.get('symbol') != symbol:
                raise ValueError('Inconsistent KuCoin batch receipt')
            code = item.get('code')
            if code == '200000':
                by_client[client] = Ack('accepted', order_id(text(item.get('orderId'))), '200000')
            else:
                by_client[client] = Ack() if item.get('orderId') else rejection(status, code)
        return [by_client.get(client, Ack()) for client in clients]

    async def write(
        self, call: Call, symbol: str, *, client: str | None = None, oid: str | None = None
    ) -> Ack:
        status, raw = await call.send(self.origin, self.sign)
        reply = row(raw)
        code = reply.get('code')
        if status != 200 or code != '200000':
            return rejection(status, code)
        data = row(reply.get('data'))
        if data.get('symbol', symbol) != symbol or data.get('clientOid', client) != client:
            return Ack()
        if oid is not None and self.origin == FUTURES:
            return (
                Ack('accepted', oid, '200000') if data.get('cancelledOrderIds') == [oid] else Ack()
            )
        validate = order_id if self.origin == FUTURES else identifier
        actual = validate(text(data.get('orderId')))
        if oid is not None and actual != oid:
            return Ack()
        return Ack('accepted', actual, '200000')
