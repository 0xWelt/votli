"""V3 API-wallet signature scope and single-request wire format."""

import time
from dataclasses import dataclass, field
from typing import TYPE_CHECKING
from urllib.parse import urlencode

from pydantic import Field

from votli.auth import eip712
from votli.core import models as m
from votli.core import transport
from votli.core.rest import decode, text
from votli.exchanges.aster.client import host, prefix


if TYPE_CHECKING:
    from votli.core.values import Row


class Auth(m.Request):
    address: eip712.Address = Field(description='Trading user address')
    signer: eip712.Address = Field(description='Existing V3 API-wallet address')
    nonce: int | None = Field(
        default=None, gt=0, lt=1 << 63, description='Unique signer nonce in microseconds'
    )
    nonce_window: int | None = Field(
        default=None, gt=0, le=60000, description='Optional deadline in milliseconds'
    )

    def check_scope(self, item: Row) -> None:
        if (
            text(item.get('user', self.address)).lower() != self.address.lower()
            or text(item.get('signer', self.signer)).lower() != self.signer.lower()
        ):
            raise ValueError('Aster account scope mismatch')


class Signatures:
    """Reserve the caller's nonce for the mutation. Each scoped read is signed separately."""

    def __init__(self, req: Auth):
        self.request = req
        self.reserved = False
        self.used = {req.nonce} if req.nonce is not None else set()

    def fresh(self) -> Auth:
        nonce = time.time_ns() // 1000
        if nonce in self.used:
            raise ValueError('Repeated Aster nonce')
        self.used.add(nonce)
        return self.request.model_copy(update={'nonce': nonce})

    def write(self) -> Auth:
        if self.reserved:
            raise ValueError('Write signature already requested')
        self.reserved = True
        return self.request if self.request.nonce is not None else self.fresh()


def typed(params: str) -> Row:
    return {
        'types': {
            'EIP712Domain': [
                {'name': k, 'type': t}
                for k, t in (
                    ('name', 'string'),
                    ('version', 'string'),
                    ('chainId', 'uint256'),
                    ('verifyingContract', 'address'),
                )
            ],
            'Message': [{'name': 'msg', 'type': 'string'}],
        },
        'primaryType': 'Message',
        'domain': {
            'name': 'AsterSignTransaction',
            'version': '1',
            'chainId': 1666,
            'verifyingContract': '0x' + '0' * 40,
        },
        'message': {'msg': params},
    }


@dataclass(frozen=True)
class Signed:
    method: str
    url: str
    params: str = field(repr=False)

    async def send(self) -> tuple[int, object]:
        headers = {'Accept': 'application/json'}
        url = self.url
        body = b''
        if self.method == 'GET':
            url += '?' + self.params
        else:
            headers['Content-Type'] = 'application/x-www-form-urlencoded'
            body = self.params.encode()
        result = await transport.send(self.method, url, headers, body)
        return result.status, decode(result.content)


def authorize(req: Auth, method: str, path: str, params: Row, *, cash: bool) -> Signed:
    nonce = req.nonce or time.time_ns() // 1000
    terms = params | {'user': req.address, 'signer': req.signer, 'nonce': nonce}
    if req.nonce_window is not None:
        terms['nonceWindow'] = req.nonce_window
    query = urlencode(sorted(terms.items()))
    url = 'https://' + host(cash=cash) + prefix(cash=cash) + path
    signature = eip712.signature(f'Aster {method} {url}', req.signer, typed(query))
    age = time.time_ns() // 1000 - nonce
    if age < 0 or age > (req.nonce_window or 60000) * 1000:
        raise ValueError('Aster nonce expired or ahead of clock')
    return Signed(method, url, query + '&signature=' + signature)


async def private(req: Auth, path: str, *, cash: bool, **params: object) -> object:
    code, data = await authorize(req, 'GET', path, params, cash=cash).send()
    check = data.get('code') if isinstance(data, dict) else None
    if check == -5050:
        raise ValueError('Aster account does not meet V3 eligibility requirements')
    if code != 200 or check is not None:
        raise ValueError('Aster signed query failed')
    return data
