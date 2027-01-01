"""Exact share and collateral units and version-specific Polygon order domains."""

import secrets
import time
from decimal import ROUND_DOWN, Decimal
from typing import TYPE_CHECKING, ClassVar, Literal, Self

from pydantic import Field, model_validator

from votli.auth.eip712 import signature
from votli.core import models as m
from votli.core.rest import row
from votli.core.values import positive
from votli.exchanges.polymarket import read
from votli.exchanges.polymarket.client import asset_id, gamma_id


if TYPE_CHECKING:
    from votli.core.values import Row


CTF = '0xE111180000d2663C0091e4f400237545B87B996B'
NEG = '0xe2222d279d744050d28e00520010520000310F59'
V2 = '0xe3333700cA9d93003F00f0F71f8515005F6c00Aa'
ZERO = '0x' + '00' * 32
TICKS = {Decimal(v) for v in ('0.1', '0.01', '0.005', '0.0025', '0.001', '0.0001')}
ORDER_FIELDS = (
    ('salt', 'uint256'),
    ('maker', 'address'),
    ('signer', 'address'),
    ('tokenId', 'uint256'),
    ('makerAmount', 'uint256'),
    ('takerAmount', 'uint256'),
    ('side', 'uint8'),
    ('signatureType', 'uint8'),
    ('timestamp', 'uint256'),
    ('metadata', 'bytes32'),
    ('builder', 'bytes32'),
)
DOMAIN_FIELDS = (
    ('name', 'string'),
    ('version', 'string'),
    ('chainId', 'uint256'),
    ('verifyingContract', 'address'),
)


class Policy(read.Scope, m.Write):
    signature_type: int = Field(ge=0, le=3, description='0 EOA, 1 proxy, 2 Safe, 3 deposit wallet')
    side: Literal['buy', 'sell']
    order_type: Literal['limit', 'market']
    unit: Literal['share', 'quote']
    time_in_force: Literal['gtc', 'gtd', 'fak', 'fok']
    post_only: bool = False
    expiration: int | None = Field(
        default=None,
        gt=0,
        lt=2**53,
        description='GTD Unix seconds. Effective expiry is one minute earlier.',
    )
    submit: bool = Field(
        default=False, description='Verify the external signature and submit once.'
    )


class PlaceOrder(Policy):
    """Place one price-bounded order. Market buys spend quote, other orders use shares."""

    outcome: str
    quantity: str
    price: str = Field(description='Limit price, maximum buy price or minimum sell price')


CANCEL_LIMIT = 1000


class CancelOrder(read.Scope, m.Write):
    """Cancel one or more live orders for the same market and funding wallet."""

    execution: ClassVar[m.Execution] = 'single_or_batch'
    order_id: str | None = Field(default=None, pattern=r'^0x[0-9a-fA-F]{64}$')
    order_ids: tuple[str, ...] | None = Field(
        default=None,
        min_length=2,
        max_length=CANCEL_LIMIT,
        description='Space-separated CLOB order hashes.',
    )

    @model_validator(mode='after')
    def validate_targets(self) -> Self:
        if (self.order_id is None) == (self.order_ids is None):
            raise ValueError('Use one order hash or a list')
        if len(set(self.ids)) != len(self.ids):
            raise ValueError('Duplicate order hash')
        return self

    @property
    def ids(self) -> tuple[str, ...]:
        return tuple(read.order_id(raw) for raw in self.order_ids or (self.order_id,))


def check_expiry(req: PlaceOrder) -> None:
    if (req.time_in_force == 'gtd') != (req.expiration is not None):
        raise ValueError('Expiration applies to GTD only')
    if req.expiration is not None and req.expiration < int(time.time()) + 180:
        raise ValueError('GTD requires at least three minutes of lead time')


def validate(req: PlaceOrder) -> None:
    gamma_id(req.symbol)
    asset_id(req.outcome)
    if (req.signer.lower() == req.maker.lower()) != (req.signature_type == 0):
        raise ValueError('Invalid signer and wallet for signature type')
    immediate = req.order_type == 'market'
    if immediate != (req.time_in_force in ('fak', 'fok')) or (immediate and req.post_only):
        raise ValueError('Select GTC/GTD for limit or FAK/FOK for market')
    check_expiry(req)
    if (req.unit == 'quote') != (immediate and req.side == 'buy'):
        raise ValueError('Only a market buy uses quote')
    price = positive(req.price)
    if price >= 1 or price % Decimal('0.0001') or positive(req.quantity) % Decimal('0.01'):
        raise ValueError('Invalid prediction price or amount precision')


def amounts(req: PlaceOrder, tick: Decimal, minimum: Decimal) -> tuple[str, str]:
    price = positive(req.price)
    if tick not in TICKS or price % tick or not tick <= price <= 1 - tick:
        raise ValueError('Price does not match this book')
    qty = positive(req.quantity)
    if req.unit == 'quote':
        precision = tick.normalize().scaleb(-2)
        shares = (qty / price).quantize(precision, rounding=ROUND_DOWN)
        if qty >= shares * (price + Decimal('0.0001')):
            raise ValueError('Market buy could exceed its price ceiling')
        usd = qty
    else:
        shares = qty
        usd = shares * price
    if shares < minimum:
        raise ValueError('Below minimum order size')
    maker, taker = (usd, shares) if req.side == 'buy' else (shares, usd)
    return str(int(maker * 1000000)), str(int(taker * 1000000))


def structure(fields: tuple[tuple[str, str], ...]) -> list[dict[str, str]]:
    return [{'name': key, 'type': kind} for key, kind in fields]


def typed(req: PlaceOrder, book: Row) -> Row:
    maker, taker = amounts(req, positive(book['tick']), positive(book['minimum']))
    contract = V2 if book['version'] == 'v2' else NEG if book['negativeRisk'] else CTF
    domain = {
        'name': 'Polymarket CTF Exchange',
        'chainId': 137,
        'version': '3' if contract == V2 else '2',
        'verifyingContract': contract,
    }
    message = {
        'maker': req.maker,
        'signer': req.maker if req.signature_type == 3 else req.signer,
        'tokenId': req.outcome,
        'makerAmount': maker,
        'takerAmount': taker,
        'side': int(req.side == 'sell'),
        'signatureType': req.signature_type,
        'timestamp': str(time.time_ns() // 1000000),
        'salt': secrets.randbelow(2**53 - 1) + 1,
        'metadata': ZERO,
        'builder': ZERO,
    }
    return {
        'primaryType': 'Order',
        'domain': domain,
        'types': {'Order': structure(ORDER_FIELDS), 'EIP712Domain': structure(DOMAIN_FIELDS)},
        'message': message,
    }


def digest(data: Row) -> str:
    from eth_account.messages import encode_typed_data
    from eth_utils import keccak

    encoded = encode_typed_data(full_message=data)
    return '0x' + keccak(b'\x19' + encoded.version + encoded.header + encoded.body).hex()


def authorize(req: PlaceOrder, data: Row) -> str:
    if req.signature_type != 3:
        return signature('Polymarket Order', req.signer, data)

    from eth_account.messages import encode_typed_data

    envelope = {
        'primaryType': 'TypedDataSign',
        'domain': data['domain'],
        'types': row(data['types'])
        | {
            'TypedDataSign': structure((('contents', 'Order'), *DOMAIN_FIELDS, ('salt', 'bytes32')))
        },
        'message': {
            'contents': data['message'],
            'name': 'DepositWallet',
            'version': '1',
            'chainId': 137,
            'verifyingContract': req.maker,
            'salt': ZERO,
        },
    }
    raw = signature('Polymarket DepositWallet', req.signer, envelope)
    encoded = encode_typed_data(full_message=data)
    description = (
        'Order(' + ','.join(f'{kind} {name}' for name, kind in ORDER_FIELDS) + ')'
    ).encode()
    return (
        raw
        + (encoded.header + encoded.body + description + len(description).to_bytes(2, 'big')).hex()
    )


def payload(req: PlaceOrder, data: Row, owner: str, signed: str) -> Row:
    order = row(data['message']) | {
        'side': req.side.upper(),
        'expiration': str(req.expiration or 0),
        'signature': signed,
    }
    return {
        'order': order,
        'owner': owner,
        'orderType': req.time_in_force.upper(),
        'deferExec': False,
        'postOnly': req.post_only,
    }
