"""Limitless CLOB EOA orders. Never reprice, switch wallets or roll a slot."""

import secrets
import time
from decimal import Decimal
from typing import TYPE_CHECKING, Literal

from pydantic import Field

from votli import models as m
from votli.cex.common import positive
from votli.cex.rest import text
from votli.eip712 import Address
from votli.prediction.limitless import approval, market
from votli.prediction.limitless.client import address, milliseconds, slug, uint


if TYPE_CHECKING:
    from votli.cex.common import Row


class PlaceOrder(m.Write, m.Symbol):
    """One direct EOA CLOB order. FOK is unpriced. FAK can spend the full maker amount."""

    address: Address = Field(description='Expected EOA signer and owner on Base')
    outcome: str = Field(description='Exact CLOB position token ID')
    side: Literal['buy', 'sell']
    quantity: str
    unit: Literal['quote', 'share']
    order_type: Literal['limit', 'market']
    price: str | None = None
    time_in_force: Literal['gtc', 'fak', 'fok']
    post_only: bool = False
    self_trade_prevention: Literal['cancel_maker', 'cancel_both', 'cancel_taker'] = Field(
        description='Maker and both may cancel existing orders.'
    )
    client_id: str | None = Field(default=None, min_length=1, max_length=128)
    fee_rate_bps: int | None = Field(
        default=None,
        ge=0,
        le=10000,
        description='Expected signed rate for a fee-enabled venue without a separate fee module',
    )
    submit: bool = Field(
        default=False,
        description='Check allowances on the public Base RPC and verify the external EIP-712 signature before sending once.',
    )


class CancelOrder(m.Write, m.Symbol):
    """Cancel one verified order using its internal UUID."""

    order_id: str


def raw(value: Decimal) -> int:
    scaled = value * 1000000
    if scaled != int(scaled) or not 0 < scaled < 1 << 256:
        raise ValueError('Not an exact raw amount')
    return int(scaled)


def amounts(req: PlaceOrder) -> tuple[int, int]:
    address(req.address)
    slug(req.symbol)
    if uint(req.outcome) == '0' or (req.client_id and req.client_id.strip() != req.client_id):
        raise ValueError('Invalid token or client ID')
    if req.post_only and req.time_in_force != 'gtc':
        raise ValueError('Only GTC accepts post-only')
    if (req.time_in_force == 'fok') != (req.order_type == 'market'):
        raise ValueError('Require GTC or FAK for limit and FOK for market')
    if (req.unit == 'quote') != (req.time_in_force == 'fok' and req.side == 'buy'):
        raise ValueError('Quote amount only for FOK buy')
    quantity = positive(req.quantity)
    if req.time_in_force == 'fok':
        if req.price is not None:
            raise ValueError('FOK has no price protection')
        maker, taker = raw(quantity), 1
    else:
        price = positive(req.price)
        if price >= 1 or price % Decimal('0.001'):
            raise ValueError('Invalid limit price')
        shares, usd = raw(quantity), raw(price * quantity)
        maker, taker = (usd, shares) if req.side == 'buy' else (shares, usd)
    if maker < 100:
        raise ValueError('Below API dust threshold')
    return maker, taker


def expiry(spec: market.Instrument) -> None:
    if spec.state != 'FUNDED' or spec.expired or time.time_ns() // 1000000 >= spec.expires_at:
        raise ValueError('Market is no longer active')


async def current(req: PlaceOrder) -> market.Instrument:
    spec = market.instrument(await market.resolve(req.symbol))
    approval.supported(spec)
    spec.select(req.outcome)
    expiry(spec)
    if spec.series:
        timeline = await market.timeline(market.GetTimeline(symbol=req.symbol, before=1, after=1))
        slots = timeline['data']
        matches = [v for v in slots if v['slug'] == req.symbol] if isinstance(slots, list) else []
        if len(matches) != 1:
            raise ValueError('No matching recurring slot')
        slot = matches[0]
        if (
            slot.get('state') != 'OPEN'
            or slot.get('tradable') is not True
            or milliseconds(slot.get('endAt')) != spec.expires_at
            or (spec.start_at and milliseconds(slot.get('startAt')) != milliseconds(spec.start_at))
        ):
            raise ValueError('Mismatched or unavailable slot')
    return spec


def fee(req: PlaceOrder, spec: market.Instrument) -> int:
    if spec.fee_module or spec.fee_enabled is False:
        if req.fee_rate_bps:
            raise ValueError('This venue signs a zero fee rate')
        return 0
    if spec.fee_enabled is not True or req.fee_rate_bps is None:
        raise ValueError('Verify the profile fee and supply --fee-rate-bps')
    return req.fee_rate_bps


def typed(req: PlaceOrder, spec: market.Instrument, maker: int, taker: int) -> Row:
    from eth_utils import to_checksum_address

    signer = to_checksum_address(req.address)
    fields = [
        ('salt', 'uint256'),
        ('maker', 'address'),
        ('signer', 'address'),
        ('taker', 'address'),
        ('tokenId', 'uint256'),
        ('makerAmount', 'uint256'),
        ('takerAmount', 'uint256'),
        ('expiration', 'uint256'),
        ('nonce', 'uint256'),
        ('feeRateBps', 'uint256'),
        ('side', 'uint8'),
        ('signatureType', 'uint8'),
    ]
    return {
        'primaryType': 'Order',
        'types': {'Order': [{'name': k, 'type': t} for k, t in fields]},
        'domain': {
            'name': 'Limitless CTF Exchange',
            'version': '1',
            'chainId': approval.CHAIN,
            'verifyingContract': to_checksum_address(text(spec.exchange)),
        },
        'message': {
            'salt': str(secrets.randbits(128)),
            'maker': signer,
            'signer': signer,
            'taker': '0x' + '0' * 40,
            'tokenId': req.outcome,
            'makerAmount': maker,
            'takerAmount': taker,
            'expiration': '0',
            'nonce': 0,
            'feeRateBps': fee(req, spec),
            'side': int(req.side == 'sell'),
            'signatureType': 0,
        },
    }
