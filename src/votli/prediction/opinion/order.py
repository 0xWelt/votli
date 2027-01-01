"""Opinion native orders. Never use an unverified quote token or switch wallet mode."""

import secrets
import time
from decimal import Decimal
from typing import TYPE_CHECKING, Literal

from pydantic import Field

from votli.auth.eip712 import Address
from votli.core import models as m
from votli.core.errors import UnsupportedError
from votli.core.rest import one, rows
from votli.core.values import positive
from votli.prediction.opinion import market
from votli.prediction.opinion.client import address, get, identifier, token
from votli.prediction.opinion.read import CHAIN
from votli.products import prediction


if TYPE_CHECKING:
    from votli.core.values import Row


USDT = '0x55d398326f99059ff775485246999027b3197955'
EXCHANGE = '0x5f45344126d6488025b0b84a3a8189f2487a7246'
SCALE = 10**18
MINIMUM_QUOTE = 5


class PlaceOrder(m.Write, m.Symbol):
    """One Safe-backed CLOB order. Use an external owner signature. No token approvals."""

    signer: Address = Field(description='Registered EOA, distinct from the funding Safe')
    maker: Address = Field(description='Trading Safe on BNB Smart Chain')
    outcome: str = Field(description='Decimal token ID of this binary market')
    side: Literal['buy', 'sell']
    quantity: str
    unit: Literal['share', 'quote']
    order_type: Literal['limit', 'market']
    price: str | None = None
    post_only: bool = False


class CancelOrder(m.Write, m.Symbol):
    """Cancel one pending order belonging to the API key after matching the market."""

    order_id: str


def amounts(req: PlaceOrder) -> tuple[int, int]:
    identifier(req.symbol)
    token(req.outcome)
    if address(req.signer).lower() == address(req.maker).lower():
        raise UnsupportedError('Separate Safe and signer required', capability='wallet_mode')
    quantity = positive(req.quantity)
    if quantity < 1:
        raise ValueError('Below SDK input minimum')
    units = int(quantity * SCALE)
    buying = req.side == 'buy'
    if req.order_type == 'market':
        if req.post_only or req.price is not None:
            raise ValueError('Market orders do not accept post-only or a price')
        if (req.unit == 'quote') != buying:
            raise ValueError('Market buys spend quote and market sells supply shares')
        if buying and quantity < MINIMUM_QUOTE:
            raise ValueError('Below minimum notional')
        return units, 0
    price = positive(req.price)
    if not Decimal('0.01') <= price <= Decimal('0.99') or price % Decimal('0.0001'):
        raise ValueError('Expected a four-decimal limit price between 0.01 and 0.99')
    numerator, denominator = price.as_integer_ratio()
    if req.unit == 'share':
        shares = units
        quote, remainder = divmod(units * numerator, denominator)
    else:
        quote = units
        shares, remainder = divmod(units * denominator, numerator)
    if remainder:
        raise ValueError('No exact price and quantity in native units')
    if quote < MINIMUM_QUOTE * SCALE:
        raise ValueError('Below minimum notional')
    return (quote, shares) if buying else (shares, quote)


def active(spec: market.Instrument) -> None:
    if (
        spec.state != 'Activated'
        or spec.resolved_at
        or spec.result_token_id
        or spec.resolution
        or (spec.cutoff_at and time.time_ns() // 10**9 >= spec.cutoff_at)
    ):
        raise ValueError('Market closed, in resolution or past cutoff')


async def current(req: PlaceOrder) -> market.Instrument:
    spec = await market.resolve(req.symbol)
    spec.select(req.outcome)
    active(spec)
    if spec.chain_id != CHAIN or spec.quote_token.lower() != USDT:
        raise UnsupportedError('BNB Smart Chain USDT market required', capability='collateral')
    data = await get('/quoteToken', chainId=CHAIN, page=1, limit=20)
    info = one(
        [
            q
            for q in rows(data.get('list'))
            if q.get('chainId') == CHAIN and address(q.get('quoteTokenAddress')).lower() == USDT
        ]
    )
    if info.get('decimal') != 18 or address(info.get('ctfExchangeAddress')).lower() != EXCHANGE:
        raise ValueError('Changed collateral scale or exchange')
    return spec


def typed(req: PlaceOrder, maker_amount: int, taker_amount: int) -> Row:
    from eth_utils import to_checksum_address

    return {
        'primaryType': 'Order',
        'types': prediction.ctf_order_types(),
        'domain': {
            'name': 'OPINION CTF Exchange',
            'version': '1',
            'chainId': int(CHAIN),
            'verifyingContract': to_checksum_address(EXCHANGE),
        },
        'message': {
            'salt': str(secrets.randbits(256)),
            'maker': to_checksum_address(req.maker),
            'signer': to_checksum_address(req.signer),
            'taker': '0x' + '0' * 40,
            'tokenId': req.outcome,
            'makerAmount': str(maker_amount),
            'takerAmount': str(taker_amount),
            'expiration': '0',
            'nonce': '0',
            'feeRateBps': '0',
            'side': str(int(req.side == 'sell')),
            'signatureType': '2',
        },
    }
