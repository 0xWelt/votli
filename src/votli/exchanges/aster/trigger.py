"""Single V3 conditionals live on the ordinary order route until terminal."""

from decimal import Decimal
from typing import TYPE_CHECKING, Literal
from uuid import uuid4

from pydantic import Field

from votli.core import models as m
from votli.core.errors import UnsupportedError
from votli.core.rest import one, row, text
from votli.core.values import Row, positive
from votli.exchanges.aster import auth, batch, market, read, trade


if TYPE_CHECKING:
    from votli.products.native import Send


class Condition(m.Write, m.Symbol, auth.Auth):
    side: Literal['buy', 'sell']
    position_side: Literal['long', 'short', 'both']
    reduce_only: bool = False
    client_id: str | None = Field(default=None, pattern=r'^[.A-Za-z0-9_:/-]{1,36}$')
    trigger_type: Literal['last', 'mark']

    @property
    def closes(self) -> bool:
        return self.reduce_only or (self.position_side, self.side) in {
            ('short', 'buy'),
            ('long', 'sell'),
        }


class PlaceTriggerOrder(Condition):
    """A native STOP or TAKE_PROFIT with a separate trigger and execution price."""

    trigger_price: str
    trigger_direction: Literal['up', 'down']
    order_type: Literal['limit', 'market']
    price: str | None = None
    time_in_force: Literal['gtc', 'ioc', 'gtx', 'hidden'] | None = None
    price_protect: bool = Field(
        default=False,
        description='Delay triggering when mark and contract prices diverge beyond triggerProtect.',
    )
    full_position: bool = Field(
        default=False,
        description='Close all matching exposure at trigger time. Market only, omit quantity, unit and reduce-only.',
    )
    quantity: str | None = None
    unit: Literal['base'] | None = None


class PlaceTrailingStop(Condition):
    """Track the selected price and trigger a native market order on reversal."""

    quantity: str
    unit: Literal['base']
    callback_pct: str = Field(description='Callback percentage from 0.1 through 5. One means 1%.')
    activation_price: str | None = None


Request = PlaceTriggerOrder | PlaceTrailingStop


def child(req: Request) -> trade.PlaceOrder | None:
    if isinstance(req, PlaceTriggerOrder) and req.full_position:
        if (
            req.quantity is not None
            or req.unit is not None
            or req.price is not None
            or req.reduce_only
            or req.time_in_force is not None
            or req.order_type != 'market'
            or (req.position_side != 'both' and not req.closes)
        ):
            raise ValueError('Close-all requires a market exit without size, price or reduce-only')
        return None
    if req.quantity is None or req.unit is None:
        raise ValueError('Specify quantity and unit for a fixed-size condition')
    return trade.PlaceOrder(
        address=req.address,
        signer=req.signer,
        symbol=req.symbol,
        quantity=req.quantity,
        unit=req.unit,
        side=req.side,
        position_side=req.position_side,
        client_id=req.client_id,
        reduce_only=req.reduce_only,
        price=req.price if isinstance(req, PlaceTriggerOrder) else None,
        order_type=req.order_type if isinstance(req, PlaceTriggerOrder) else 'market',
        time_in_force=req.time_in_force if isinstance(req, PlaceTriggerOrder) else None,
    )


def parameters(req: Request, leg: trade.PlaceOrder | None) -> Row:
    if leg is None:
        data: Row = {
            'symbol': req.symbol,
            'side': req.side.upper(),
            'positionSide': req.position_side.upper(),
            'closePosition': 'true',
            'newClientOrderId': req.client_id or uuid4().hex,
        }
    else:
        data = trade.params(leg, cash=False)
    data['workingType'] = 'CONTRACT_PRICE' if req.trigger_type == 'last' else 'MARK_PRICE'
    if isinstance(req, PlaceTriggerOrder):
        positive(req.trigger_price)
        stop = (req.side == 'buy') == (req.trigger_direction == 'up')
        kind = 'STOP' if stop else 'TAKE_PROFIT'
        data.update(
            type=kind + ('_MARKET' if req.order_type == 'market' else ''),
            stopPrice=req.trigger_price,
        )
        if req.price_protect:
            data['priceProtect'] = 'TRUE'
    else:
        if not Decimal('0.1') <= positive(req.callback_pct) <= 5:
            raise ValueError('Invalid trailing callback percentage')
        data.update(type='TRAILING_STOP_MARKET', callbackRate=req.callback_pct)
        if req.activation_price is not None:
            positive(req.activation_price)
            data['activationPrice'] = req.activation_price
    return data


async def validate(req: Request, leg: trade.PlaceOrder | None, data: Row) -> Row:
    listings, _, _ = await market.universe(product='usdt_perpetual')
    raw = one([item for item in listings if item.get('symbol') == req.symbol])
    spec = market.parse(raw, product='usdt_perpetual')
    if data['type'] not in spec.order_types:
        raise UnsupportedError('Unavailable trigger order type', capability='order_type')
    if leg:
        trade.validate(spec, leg, data)
    facts: Row = {}
    if isinstance(req, PlaceTriggerOrder) and req.price_protect:
        positive(raw.get('triggerProtect'))
        facts['triggerProtect'] = raw['triggerProtect']
    mark = req.trigger_type == 'mark'
    snapshot = market.match(
        await market.public(
            'premiumIndex' if mark else 'ticker/24hr', cash=False, symbol=req.symbol
        ),
        req.symbol,
    )
    ref = positive(snapshot.get('markPrice' if mark else 'lastPrice'))
    price = req.trigger_price if isinstance(req, PlaceTriggerOrder) else req.activation_price
    if price is not None:
        value = positive(price)
        if not spec.price_min <= value <= spec.price_max or value % spec.price_tick:
            raise ValueError('Invalid trigger or activation price tick')
        up = (
            req.trigger_direction == 'up'
            if isinstance(req, PlaceTriggerOrder)
            else req.side == 'sell'
        )
        if value == ref or (value > ref) != up:
            raise ValueError('Trigger or activation already crossed')
    return facts | {'referencePrice': format(ref, 'f')}


async def prepare(req: Request) -> Row:
    if not market.token(req.symbol).endswith('USDT'):
        raise ValueError('Select a USDT perpetual')
    leg = child(req)
    data = parameters(req, leg)
    checked = req.check or req.submit
    facts = await validate(req, leg, data) if checked else {}
    return facts | {
        'instId': req.symbol,
        'address': req.address,
        'signer': req.signer,
        'order': data,
        'quantityUnit': 'base',
        'instrumentChecked': checked,
        'fullPosition': leg is None,
        'lookup': batch.lookup(req, req.symbol, '--client-id=' + text(data['newClientOrderId'])),
        'warning': 'Verify the order ID, trigger status, fills and remaining position. A close-all applies to the position at activation.'
        if leg is None
        else 'Verify the original order ID, trigger status, fills and remaining exposure after activation.',
    }


def report(req: Request, params: Row, code: int, raw: Row) -> Row:
    if code != 200 or raw.get('code') is not None:
        return trade.rejection(code, raw)
    req.check_scope(raw)
    item = read.order(raw, req.symbol, cash=False)
    child_type = 'LIMIT' if 'price' in params else 'MARKET'
    if (
        item.get('origType') != params['type']
        or item.get('type') not in (params['type'], child_type)
        or item['clientOrderId'] != params['newClientOrderId']
        or item['side'] != params['side']
        or item['positionSide'] != params['positionSide']
        or item.get('workingType') != params['workingType']
        or item.get('closePosition') is not ('closePosition' in params)
        or ('quantity' in params and positive(item['origQty']) != positive(params['quantity']))
        or (
            'closePosition' not in params
            and req.position_side == 'both'
            and item.get('reduceOnly') is not req.reduce_only
        )
        or (
            'price' in params
            and (
                positive(item.get('price')) != positive(params['price'])
                or item.get('timeInForce') != params['timeInForce']
            )
        )
    ):
        return {}
    if isinstance(req, PlaceTriggerOrder):
        if (
            positive(item.get('stopPrice')) != positive(req.trigger_price)
            or item.get('priceProtect') is not req.price_protect
        ):
            return {}
    elif positive(item.get('priceRate')) != positive(req.callback_pct) or (
        req.activation_price is not None
        and positive(item.get('activatePrice')) != positive(req.activation_price)
    ):
        return {}
    return trade.placement_status(item)


async def authorize(req: Request, plan: Row) -> Send:
    params = row(plan['order'])
    scope = auth.Signatures(req)
    opened = await read.pending(scope.fresh(), req.symbol, cash=False)
    if any(i['clientOrderId'] == params['newClientOrderId'] for i in opened):
        raise ValueError('Client ID already in use')
    size = positive(req.quantity) if req.closes and req.quantity is not None else Decimal(0)
    await batch.check_position(
        scope,
        req.symbol,
        req.position_side.upper(),
        req.side.upper(),
        None if 'closePosition' in params else size,
        opened,
    )
    signed = auth.authorize(scope.write(), 'POST', 'order', params, cash=False)

    async def send() -> Row:
        code, raw = await signed.send()
        return report(req, params, code, row(raw))

    return send
