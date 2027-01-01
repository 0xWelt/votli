"""HTX Signature V2 uses sorted query parameters for GET and authentication only for POST."""

import base64
import hmac
import json
from datetime import UTC, datetime
from decimal import Decimal
from typing import TYPE_CHECKING
from urllib.parse import quote, urlencode

from votli.auth.profiles import credential
from votli.core import transport
from votli.core.errors import RejectedError
from votli.core.rest import Call, invalid, row, unique
from votli.core.transport import Network


if TYPE_CHECKING:
    from votli.core.values import Row


FUTURES = 'api.hbdm.com'
SPOT = 'api.huobi.pro'
SPOT_NETWORK = Network(frozenset({SPOT}), account='htx')
CONTRACT_NETWORK = Network(frozenset({SPOT, FUTURES}), account='htx')
SWAP = '/swap-api/v1/swap_'
DELIVERY = '/api/v1/contract_'


def family(symbol: str) -> str:
    return SWAP if symbol.endswith('-USD') else DELIVERY


def collateral(symbol: str) -> str:
    return symbol[:-4] if family(symbol) == SWAP else symbol[:-6]


def envelope(status: int, raw: object, *, v5: bool) -> Row:
    item = row(raw)
    if status != 200 or (item.get('code') != 200 if v5 else item.get('status') != 'ok'):
        raise RejectedError('HTX query failed')
    return item


async def public(path: str, *, spot: bool = False, **params: object) -> Row:
    host = SPOT if spot else FUTURES
    return envelope(*await Call(path, params).send('https://' + host), v5=path.startswith('/v5/'))


class Client:
    def __init__(self, *, spot: bool = False) -> None:
        self.host = SPOT if spot else FUTURES
        self.key, self.secret = credential('htx')

    async def request(
        self, path: str, payload: Row | list[Row] | None = None, /, **params: object
    ) -> tuple[int, Row]:
        method = 'POST' if payload is not None else 'GET'
        args = params | {
            'AccessKeyId': self.key,
            'SignatureMethod': 'HmacSHA256',
            'SignatureVersion': '2',
            'Timestamp': datetime.now(UTC).strftime('%Y-%m-%dT%H:%M:%S'),
        }
        query = urlencode(sorted(args.items()), quote_via=quote)
        source = '\n'.join((method, self.host, path, query))
        signature = base64.b64encode(hmac.digest(self.secret.encode(), source.encode(), 'sha256'))
        body = (
            b''
            if payload is None
            else json.dumps(payload, separators=(',', ':'), allow_nan=False).encode()
        )
        url = (
            'https://' + self.host + path + '?' + query + '&Signature=' + quote(signature, safe='')
        )
        res = await transport.send(method, url, {'Content-Type': 'application/json'}, body)
        raw = json.loads(
            res.content, parse_float=Decimal, object_pairs_hook=unique, parse_constant=invalid
        )
        return res.status, row(raw)

    async def get(self, path: str, **params: object) -> object:
        reply = envelope(*await self.request(path, **params), v5=path.startswith(('/v5/', '/v2/')))
        return reply.get('data')
