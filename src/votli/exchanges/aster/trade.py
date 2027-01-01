"""Aster V3 forms. Preserve exact quantities and never retry a signed write."""

from typing import TYPE_CHECKING, Literal
from uuid import uuid4

from pydantic import Field

from votli.core import models as m
from votli.core.errors import UnsupportedError
from votli.core.rest import row, text
from votli.core.values import Row, number, positive
from votli.exchanges.aster import auth, market, read


if TYPE_CHECKING:
    from votli.products.native import Send


class PlaceOrder(m.Write, m.Symbol, auth.Auth):
    """Submit a signed limit or market order for the selected V3 product."""

    submit: bool = Field(
        default=False, description='Verify the external signature and submit once.'
    )
    order_type: Literal['limit', 'market']
    side: Literal['buy', 'sell']
    unit: Literal['base', 'quote']
    quantity: str
    price: str | None = None
    time_in_force: Literal['gtc', 'ioc', 'gtx', 'hidden'] | None = None
    position_side: Literal['long', 'short', 'both'] | None = Field(
        default=None,
        description='Perpetuals require long or short for hedge mode, both for one-way mode.',
    )
    reduce_only: bool = False
    client_id: str | None = Field(default=None, pattern=r'^[.A-Za-z0-9_:/-]{1,36}$')


class CancelOrder(read.GetOrder, m.Write):
    """Cancel a single order or a native futures batch by exact IDs."""

    order_ids: tuple[str, ...] | None = Field(
        default=None,
        min_length=2,
        max_length=10,
        description='Distinct futures order IDs for one symbol. Never cancels an entire book.',
    )

    def check_reference(self) -> None:
        if self.order_ids is None:
            super().check_reference()
            return
        if (
            self.order_id is not None
            or self.client_id is not None
            or len(set(self.order_ids)) != len(self.order_ids)
        ):
            raise ValueError('Select a single reference or distinct IDs')
        for oid in self.order_ids:
            read.order_id(oid)

    submit: bool = Field(
        default=False, description='Verify the external signature and submit once.'
    )


def params(req: PlaceOrder, *, cash: bool) -> Row:
    positive(req.quantity)
    data: Row = {
        'symbol': market.token(req.symbol),
        'side': req.side.upper(),
        'type': req.order_type.upper(),
        'newClientOrderId': req.client_id or uuid4().hex,
    }
    if cash:
        if req.position_side or req.reduce_only:
            raise UnsupportedError(
                'Spot orders do not take position flags', capability='position_side'
            )
    else:
        if not req.symbol.endswith('USDT') or req.position_side is None:
            raise ValueError('Select a USDT contract and explicit position side')
        data['positionSide'] = req.position_side.upper()
        if req.reduce_only:
            if req.position_side != 'both':
                raise UnsupportedError(
                    'Hedge orders cannot send reduceOnly', capability='reduce_only'
                )
            data['reduceOnly'] = 'true'
    if req.unit == 'quote':
        if not cash or req.order_type != 'market' or req.side != 'buy':
            raise UnsupportedError(
                'Quote amount requires a spot market buy', capability='quote_order_qty'
            )
        data['quoteOrderQty'] = req.quantity
    else:
        data['quantity'] = req.quantity
    if req.order_type == 'limit':
        positive(req.price)
        data.update(price=req.price, timeInForce=(req.time_in_force or 'gtc').upper())
    elif req.price is not None or req.time_in_force is not None:
        raise ValueError('Unexpected field on a market order')
    return data


def validate(spec: market.Instrument, req: PlaceOrder, data: Row) -> None:
    if data['type'] not in spec.order_types:
        raise UnsupportedError('Unavailable order type', capability='order_type')
    if 'timeInForce' in data and data['timeInForce'] not in spec.time_in_force:
        raise UnsupportedError('Unavailable time in force', capability='time_in_force')
    qty = positive(req.quantity)
    if req.unit == 'base':
        lower, upper, step = (
            (spec.market_min, spec.market_max, spec.market_step)
            if req.order_type == 'market'
            else (spec.minimum, spec.limit_max, spec.step)
        )
        if not lower <= qty <= upper or qty % step:
            raise ValueError('Invalid native size or step')
    if req.price is not None:
        price = positive(req.price)
        if not spec.price_min <= price <= spec.price_max or price % spec.price_tick:
            raise ValueError('Invalid native price or tick')
        notional = qty * price
    elif req.unit == 'quote':
        notional = qty
    else:
        return
    closing = req.reduce_only or (req.position_side, req.side) in {
        ('short', 'buy'),
        ('long', 'sell'),
    }
    if (notional < spec.min_notional and not closing) or (
        spec.max_notional is not None and notional > spec.max_notional
    ):
        raise ValueError('Notional outside native bounds')


async def prepare(req: PlaceOrder | CancelOrder, *, cash: bool) -> Row:
    if isinstance(req, CancelOrder) and req.order_ids is not None:
        raise ValueError('Batch cancellation requires the batch route')
    symbol = market.token(req.symbol)
    if not cash and not symbol.endswith('USDT'):
        raise ValueError('Select the exact USDT symbol')
    data = params(req, cash=cash) if isinstance(req, PlaceOrder) else req.params()
    if req.check or req.submit:
        spec = await market.trading_instrument(symbol, cash=cash)
        if isinstance(req, PlaceOrder):
            validate(spec, req, data)
    client = data.get('newClientOrderId') or data.get('origClientOrderId')
    reference = (
        '--order-id ' + text(data['orderId'])
        if 'orderId' in data
        else '--client-id=' + text(client)
    )
    product = 'spot' if cash else 'usdt_perpetual'
    lookup = f'vt --venue aster --product {product} trade get-order --symbol {symbol} --address {req.address} --signer {req.signer} {reference}'
    return {
        'address': req.address,
        'signer': req.signer,
        'instId': symbol,
        'order': data,
        'lookup': lookup,
        'instrumentChecked': req.check or req.submit,
        **(
            {'warning': 'Native liquidity and market notional remain unverified.'}
            if isinstance(req, PlaceOrder) and req.order_type == 'market'
            else {}
        ),
        'quantityUnit': req.unit if isinstance(req, PlaceOrder) else 'base',
    }


def authorize(req: PlaceOrder | CancelOrder, plan: Row, *, cash: bool) -> Send:
    method = 'POST' if isinstance(req, PlaceOrder) else 'DELETE'
    data = row(plan['order'])
    signed = auth.authorize(req, method, 'order', data, cash=cash)

    async def send() -> Row:
        code, raw = await signed.send()
        return receipt(req, data, code, row(raw), cash=cash)

    return send


def check_terms(req: PlaceOrder, data: Row, item: Row) -> None:
    if (
        item.get('side') != data['side']
        or item.get('positionSide') != data.get('positionSide')
        or item.get('type') != data['type']
        or (req.unit == 'base' and positive(item.get('origQty')) != positive(req.quantity))
        or (
            req.price
            and (
                number(item.get('price')) != positive(req.price)
                or item.get('timeInForce') != data['timeInForce']
            )
        )
        or (req.unit == 'quote' and number(item.get('cumQuote')) > positive(req.quantity))
        or (req.position_side == 'both' and item.get('reduceOnly', False) is not req.reduce_only)
    ):
        raise ValueError('Order receipt terms mismatch')


def rejection(code: int, raw: Row) -> Row:
    error = raw.get('code')
    if (
        type(error) is int
        and error
        in {
            -1021,
            -1022,
            -1100,
            -1102,
            -1111,
            -2010,
            -2011,
            -2018,
            -2019,
            -2021,
            -2022,
            -4164,
            -4227,
            -5050,
        }
        and 400 <= code < 500
        and not raw.keys() & {'orderId', 'clientOrderId', 'status'}
    ):
        return {'status': 'rejected', 'exchangeCode': error}
    return {}


def receipt(req: PlaceOrder | CancelOrder, data: Row, code: int, raw: Row, *, cash: bool) -> Row:
    if code != 200 or raw.get('code') is not None:
        return rejection(code, raw)
    req.check_scope(raw)
    item = read.order(raw, req.symbol, cash=cash)
    reference = data.get('newClientOrderId') or data.get('origClientOrderId')
    if ('orderId' in data and data['orderId'] != item['orderId']) or (
        reference and item['clientOrderId'] != reference
    ):
        return {}
    state = item['nativeStatus']
    if isinstance(req, CancelOrder):
        return item | {'status': 'accepted'} if state == 'CANCELED' else {}
    check_terms(req, data, raw)
    return placement_status(item)


def placement_status(item: Row) -> Row:
    state = item['nativeStatus']
    size = number(item.get('executedQty'))
    original = number(item.get('origQty'))
    if (state == 'FILLED' and size == original and size > 0) or (state == 'NEW' and size == 0):
        return item | {'status': 'accepted'}
    if state in ('PARTIALLY_FILLED', 'EXPIRED', 'CANCELED') and 0 < size < original:
        return item | {'status': 'partial'}
    if state in ('REJECTED', 'EXPIRED', 'CANCELED') and size == 0:
        return item | {'status': 'rejected'}
    return {}
