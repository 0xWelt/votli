"""Native order terms and single-action external signing."""

import json
import re
import time
from decimal import Decimal
from typing import TYPE_CHECKING, Literal

from pydantic import Field

from votli.auth.terminal import hidden_input
from votli.core import models as m
from votli.core.errors import UnsupportedError
from votli.core.rest import Call, row, text, unique
from votli.core.values import Row, positive
from votli.exchanges.hyperliquid import market, read
from votli.exchanges.hyperliquid.client import ORIGIN, info


if TYPE_CHECKING:
    from collections.abc import Callable

    from votli.products.native import Send


class Action(m.Write, m.Symbol):
    submit: bool = Field(
        default=False, description='Request a native signature in the terminal and submit once.'
    )
    address: read.Address = Field(
        description='Mainnet trading user address. Vault and subaccount orders are unavailable.'
    )
    asset_id: int = Field(ge=0, le=99999, description='Numeric order asset from get-instrument')
    nonce: int | None = Field(
        default=None, gt=0, lt=1 << 64, description='Signer nonce in milliseconds'
    )
    expires_after: int | None = Field(
        default=None, gt=0, lt=1 << 64, description='Native action expiration in milliseconds'
    )


class PlaceOrder(Action):
    """Native limit order. Use an external signer for the exact action on mainnet."""

    side: Literal['buy', 'sell']
    order_type: Literal['limit', 'market'] = Field(
        default='limit', description='Only native limit orders are supported.'
    )
    price: str | None = Field(default=None, description='Required native limit price.')
    quantity: str
    unit: Literal['base']
    time_in_force: Literal['gtc', 'ioc', 'alo'] = 'gtc'
    client_id: read.ClientId | None = None
    reduce_only: bool = False


class CancelOrder(Action, read.GetOrder):
    """Cancel one native order by numeric ID or client ID."""


def decimal(value: Decimal) -> str:
    return format(value.normalize(), 'f')


def action(req: PlaceOrder | CancelOrder, spec: market.Instrument | None) -> Row:
    if isinstance(req, CancelOrder):
        if req.order_id is not None:
            return {'type': 'cancel', 'cancels': [{'a': req.asset_id, 'o': req.oid}]}
        return {'type': 'cancelByCloid', 'cancels': [{'asset': req.asset_id, 'cloid': req.oid}]}
    return {'type': 'order', 'orders': [limit(req, spec)], 'grouping': 'na'}


def order_price(value: object, spec: market.Instrument | None) -> str:
    px = positive(value).normalize()
    if px != px.to_integral_value() and len(px.as_tuple().digits) > 5:
        raise ValueError('Price exceeds five significant figures')
    if spec and px != px.quantize(Decimal(1).scaleb(-spec.max_price_decimals)):
        raise ValueError('Too many price decimals')
    return decimal(px)


def limit(req: PlaceOrder, spec: market.Instrument | None) -> Row:
    size = positive(req.quantity).normalize()
    if spec and size != size.quantize(Decimal(1).scaleb(-spec.size_decimals)):
        raise ValueError('Too many size decimals')
    order: Row = {
        'a': req.asset_id,
        'b': req.side == 'buy',
        'p': order_price(req.price, spec),
        's': decimal(size),
        'r': req.reduce_only,
        't': {'limit': {'tif': req.time_in_force.title()}},
    }
    if req.client_id:
        order['c'] = req.client_id.lower()
    return order


def lookup(req: PlaceOrder | CancelOrder, product: str) -> str:
    root = f'vt --venue hyperliquid --product {product} trade'
    selector = f'--address {req.address} --symbol {req.symbol}'
    if isinstance(req, CancelOrder) and req.order_id:
        return f'{root} get-order {selector} --order-id {req.order_id}'
    if req.client_id:
        return f'{root} get-order {selector} --client-id {req.client_id.lower()}'
    return f'{root} get-open-orders {selector}'


async def prepare(req: PlaceOrder | CancelOrder, *, cash: bool) -> Row:
    if isinstance(req, PlaceOrder):
        if req.order_type != 'limit':
            raise UnsupportedError(
                'Only native limit orders are supported', capability='market_order'
            )
        if cash and req.reduce_only:
            raise UnsupportedError('Spot has no reduce-only flag', capability='reduce_only')
    spec = await resolve(req, cash=cash)
    return envelope(req, action(req, spec), 'spot' if cash else 'usdc_perpetual', spec is not None)


async def resolve(req: Action, *, cash: bool) -> market.Instrument | None:
    if cash:
        if req.asset_id < 10000 or req.symbol != (
            'PURR/USDC' if req.asset_id == 10000 else f'@{req.asset_id - 10000}'
        ):
            raise ValueError('Spot symbol and order asset mismatch')
    elif req.asset_id >= 10000 or not re.fullmatch(r'[A-Za-z0-9._-]{1,64}', req.symbol):
        raise ValueError('Invalid perpetual identifier')
    spec = None
    if req.submit or req.check:
        spec = market.resolve(await market.instruments(cash=cash), req.symbol)
        if spec.asset_id != req.asset_id or spec.delisted:
            raise ValueError('Native asset ID or listing changed')
    return spec


def envelope(req: PlaceOrder | CancelOrder, native: Row, product: str, checked: bool) -> Row:
    return packet(req, native, checked) | {'lookup': lookup(req, product)}


def packet(req: Action, native: Row, checked: bool) -> Row:
    nonce = req.nonce or time.time_ns() // 1_000_000
    payload: Row = {'action': native, 'nonce': nonce}
    if req.expires_after:
        payload['expiresAfter'] = req.expires_after
    return {
        'network': 'mainnet',
        'address': req.address,
        'instId': req.symbol,
        'quantityUnit': 'base',
        'payload': payload,
        'instrumentChecked': checked,
    }


def recover(payload: Row, signature: Row) -> str:
    from eth_keys.exceptions import BadSignature
    from eth_utils.exceptions import ValidationError
    from hyperliquid.utils.signing import recover_agent_or_user_from_l1_action

    if (
        set(signature) != {'r', 's', 'v'}
        or type(signature['v']) is not int
        or signature['v'] not in (27, 28)
        or any(not re.fullmatch(r'0x[0-9A-Fa-f]{1,64}', text(signature[k])) for k in ('r', 's'))
    ):
        raise ValueError('Expected one native signature')
    try:
        return recover_agent_or_user_from_l1_action(
            payload['action'], signature, None, payload['nonce'], payload.get('expiresAfter'), True
        ).lower()
    except BadSignature, ValidationError, ValueError, OverflowError:
        raise ValueError('Invalid external signature') from None


async def authorize(req: PlaceOrder | CancelOrder, plan: Row) -> Send:
    if isinstance(req, CancelOrder):
        current = await read.order(req)
        if current.get('nativeStatus') not in ('open', 'triggered'):
            raise ValueError('No matching active order')
    return await signed_send(req, plan, lambda code, reply: receipt(req, code, reply))


async def signed_send(req: Action, plan: Row, interpret: Callable[[int, Row], Row]) -> Send:
    payload = row(plan['payload'])
    (signed,) = hidden_input('Hyperliquid mainnet external signature', ('JSON (r, s, v)',))
    signature = row(json.loads(signed, object_pairs_hook=unique))
    signer = recover(payload, signature)
    role = row(await info('userRole', user=signer))
    if role.get('role') == 'agent':
        owner = text(row(role.get('data')).get('user')).lower()
    elif role.get('role') == 'user':
        owner = signer
    else:
        raise ValueError('Unverified trading account')
    if owner != req.address.lower():
        raise ValueError('Signer and account mismatch')
    now = time.time_ns() // 1_000_000
    nonce = market.uint(payload['nonce'])
    if not (now - 172800000 < nonce < now + 86400000) or (
        req.expires_after and req.expires_after <= now
    ):
        raise ValueError('Invalid nonce or expired action')

    async def send() -> Row:
        code, data = await Call(
            '/exchange', method='POST', payload=payload | {'signature': signature}
        ).send(ORIGIN)
        return interpret(code, row(data))

    return send


def receipt(req: PlaceOrder | CancelOrder, code: int, reply: Row) -> Row:
    if code != 200:
        raise ValueError('Unverified HTTP status')
    if reply.get('status') == 'err' and isinstance(reply.get('response'), str):
        return {'status': 'rejected'}
    response = row(reply.get('response'))
    expected = 'order' if isinstance(req, PlaceOrder) else 'cancel'
    if reply.get('status') != 'ok' or response.get('type') != expected:
        return {}
    statuses = row(response.get('data')).get('statuses')
    if not isinstance(statuses, list) or len(statuses) != 1:
        raise ValueError('Expected one receipt')
    state = statuses[0]
    if isinstance(state, dict) and set(state) == {'error'} and isinstance(state['error'], str):
        return {'status': 'rejected'}
    if isinstance(req, CancelOrder):
        return {'status': 'accepted', 'reference': str(req.oid)} if state == 'success' else {}
    return order_receipt(req, row(state))


def order_receipt(req: PlaceOrder, value: Row) -> Row:
    if set(value) not in ({'resting'}, {'filled'}):
        return {}
    key = next(iter(value))
    if key == 'resting' and req.time_in_force == 'ioc':
        return {}
    native = row(value[key])
    oid = market.uint(native.get('oid'))
    if not 0 < oid < 1 << 64 or (
        native.get('cloid') and text(native['cloid']).lower() != (req.client_id or '').lower()
    ):
        return {}
    result: Row = {'status': 'accepted', 'orderId': str(oid), 'nativeStatus': key}
    if key == 'filled':
        done = positive(native.get('totalSz'))
        price = positive(native.get('avgPx'))
        limit = positive(req.price)
        if (req.side == 'buy' and price > limit) or (req.side == 'sell' and price < limit):
            return {}
        if done > positive(req.quantity):
            return {}
        if done < positive(req.quantity):
            result['status'] = 'partial'
        result.update(totalSz=decimal(done), avgPx=decimal(price))
    return result
