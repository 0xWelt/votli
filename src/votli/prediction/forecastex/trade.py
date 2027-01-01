"""Single native purchase or cancel. Never submit a broker reply or synthesize a sale."""

from decimal import Decimal
from typing import TYPE_CHECKING, Literal
from uuid import uuid4

from pydantic import Field

from votli.core import models as m
from votli.core.errors import UnsupportedError
from votli.core.rest import Call, one, row, rows, text
from votli.core.values import positive
from votli.prediction.forecastex import market, orders, rules
from votli.prediction.forecastex.client import ORIGIN, PREFIX, Session, identifier
from votli.prediction.forecastex.orders import ClientId


if TYPE_CHECKING:
    from votli.core.values import Row
    from votli.products.native import Send


class PlaceOrder(m.Write, orders.Target):
    """Buy the specified contract only. IBKR may net existing opposite positions."""

    outcome: Literal['yes', 'no'] = Field(
        description='Expected side of the given conid. Never translated to a different contract.'
    )
    side: Literal['buy']
    unit: Literal['contract']
    quantity: str
    order_type: Literal['limit']
    price: str
    time_in_force: Literal['day', 'gtc', 'ioc']
    client_id: ClientId | None = Field(
        default=None, description='Unique cOID for 24 hours. Generated if omitted.'
    )


class CancelOrder(m.Write, orders.Target):
    """Request cancellation of one verified ForecastEx order. No all-order sentinel."""

    order_id: str


def lookup(req: orders.Target, *, order_id: str | None = None, client_id: str | None = None) -> str:
    flag = (
        '--order-id ' + identifier(order_id)
        if order_id is not None
        else '--client-id ' + text(client_id)
    )
    return f'vt --venue forecastex --product prediction trade get-order --account {req.account} --symbol {identifier(req.symbol)} {flag}'


def prepare(req: PlaceOrder | CancelOrder) -> Row:
    if req.check:
        raise UnsupportedError(
            'IBKR data requires a private session. Use account get-trading-rules.',
            capability='public_check',
        )
    symbol = identifier(req.symbol)
    plan = req.model_dump(mode='json', exclude={'check', 'submit', 'client_id'}) | {
        'instId': symbol
    }
    if isinstance(req, CancelOrder):
        return plan | {'lookup': lookup(req, order_id=req.order_id)}
    quantity = positive(req.quantity)
    price = positive(req.price)
    if quantity != int(quantity) or price >= 1 or price % Decimal('0.01'):
        raise ValueError('Expected whole contracts priced from USD 0.01 to 0.99 in cents')
    client = req.client_id or uuid4().hex
    return plan | {
        'clientId': client,
        'lookup': lookup(req, client_id=client),
        'currency': 'USD',
        'limitNotional': format(quantity * price, 'f'),
        'warning': 'A purchase can reduce an opposite position or reverse exposure through broker netting.',
    }


async def placement(session: Session, req: PlaceOrder, plan: Row, flags: Row) -> Call:
    if flags.get('allowEventTrading') is not True or flags.get('allowEventContract') is not True:
        raise ValueError('Event trading permissions unconfirmed')
    if flags.get('allowCustomerTime') is not False:
        raise UnsupportedError('Cannot provide a manual order time', capability='manual_order_time')
    spec = await market.resolve(session, req.symbol)
    terms = await market.rules(session, spec)
    rules.contract_static(spec, terms, req.outcome)
    buying = await rules.account_rules(session, spec, req.account)
    quantity = int(positive(req.quantity))
    price = positive(req.price)
    rules.permits(buying, quantity, price, req.time_in_force)
    ticket = {
        'acctId': req.account,
        'side': 'BUY',
        'quantity': quantity,
        'conid': int(spec.symbol),
        'orderType': 'LMT',
        'listingExchange': 'FORECASTEX',
        'tif': req.time_in_force.upper(),
        'price': price,
        'cOID': text(plan['clientId']),
    }
    rules.contract_static(spec, terms, req.outcome)
    return Call(
        PREFIX + '/iserver/account/' + req.account + '/orders',
        method='POST',
        payload={'orders': [ticket]},
    )


async def cancel(session: Session, req: CancelOrder) -> Call:
    await market.resolve(session, req.symbol)
    current = await orders.detail(session, req, req.order_id)
    if not current['cancelEnabled'] or current['orderStatus'] not in ('Submitted', 'PreSubmitted'):
        raise ValueError('Cannot confirm a cancellable order')
    return Call(
        PREFIX + '/iserver/account/' + req.account + '/order/' + identifier(req.order_id),
        method='DELETE',
    )


def cancellation(req: CancelOrder, data: Row) -> Row:
    if (
        data.get('error')
        or data.get('msg') != 'Request was submitted'
        or identifier(data.get('order_id')) != req.order_id
    ):
        return {}
    immediate = data.get('conid') == -1 and 'account' in data and data['account'] is None
    if not immediate and (
        identifier(data.get('conid')) != req.symbol or data.get('account') != req.account
    ):
        return {}
    return {
        'status': 'accepted',
        'orderId': req.order_id,
        'warning': 'Request acknowledged. Verify cancellation and any late fills.',
    }


def placed(req: PlaceOrder, plan: Row, body: object) -> Row:
    replies = body if isinstance(body, list) else [body]
    if any(
        isinstance(item, dict) and {'id', 'message', 'messageIds'}.intersection(item)
        for item in replies
    ):
        return {
            'status': 'unknown',
            'replyRequired': True,
            'lookup': None,
            'warning': 'Stop. The broker requires immediate review. Another request may cancel the pending instruction. No warning accepted.',
        }
    raw = one(rows(body))
    if raw.get('error'):
        return {}
    oid = identifier(raw.get('order_id'))
    if (
        raw.get('account', req.account) != req.account
        or raw.get('acctId', req.account) != req.account
        or identifier(raw.get('conid', req.symbol)) != req.symbol
        or raw.get('cOID', plan['clientId']) != plan['clientId']
        or raw.get('order_ref', plan['clientId']) != plan['clientId']
    ):
        return {}
    status = text(raw.get('order_status'))
    return {
        'status': 'accepted' if status in ('Submitted', 'Filled') else 'unknown',
        'orderId': oid,
        'orderStatus': status,
        'clientId': plan['clientId'],
        'lookup': lookup(req, order_id=oid),
    }


async def authorize(req: PlaceOrder | CancelOrder, plan: Row) -> Send:
    session = Session.load()
    flags = await session.brokerage(req.account)
    if flags.get('isPaper') is not False:
        raise UnsupportedError(
            'Expected an identified live brokerage session', capability='session'
        )
    call = (
        await placement(session, req, plan, flags)
        if isinstance(req, PlaceOrder)
        else await cancel(session, req)
    )

    async def send() -> Row:
        status, body = await call.send(ORIGIN, session.headers)
        if (
            status in (200, 400, 401, 403)
            and isinstance(body, dict)
            and set(body) == {'error'}
            and isinstance(body['error'], str)
            and body['error'].strip()
        ):
            return {'status': 'rejected'}
        if status != 200:
            return {}
        if isinstance(req, CancelOrder):
            return cancellation(req, row(body))
        return placed(req, plan, body)

    return send
