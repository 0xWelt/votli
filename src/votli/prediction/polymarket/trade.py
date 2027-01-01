"""Preview, authorize externally, then send exactly one CLOB order or cancellation."""

from typing import TYPE_CHECKING

from votli.core.rest import Call, fields, row, text
from votli.prediction.polymarket import client, market, order, read
from votli.prediction.polymarket.auth import Session
from votli.prediction.polymarket.order import CancelOrder, PlaceOrder


if TYPE_CHECKING:
    from votli.core.values import Row
    from votli.products.native import Send


SITE = 'polymarket.com'


def lookup(req: PlaceOrder | CancelOrder, order_id: str) -> str:
    return f'vt --venue polymarket --product prediction trade get-order --symbol {req.symbol} --maker {req.maker} --signer {req.signer} --order-id {order_id}'


async def prepare(req: PlaceOrder | CancelOrder) -> Row:
    plan = req.model_dump(mode='json', exclude={'check', 'submit'})
    if isinstance(req, CancelOrder):
        client.gamma_id(req.symbol)
        if req.check:
            await market.resolve(req.symbol)
            plan['instrumentChecked'] = True
        return plan | {'lookup': lookup(req, req.order_id)}
    order.validate(req)
    if req.expiration:
        plan['effectiveExpiry'] = req.expiration - 60
    if not (req.check or req.submit):
        return plan
    depth = await market.book(
        market.GetOrderBook(symbol=req.symbol, outcome=req.outcome, limit=1), trading=True
    )
    typed = order.typed(req, depth)
    digest = order.digest(typed)
    return plan | {
        'book': depth,
        'instrumentChecked': True,
        'orderId': digest,
        'typedData': typed,
        'lookup': lookup(req, digest),
    }


async def preflight(session: Session, req: PlaceOrder, data: Row) -> None:
    if (await client.get(SITE, '/api/geoblock')).get('blocked') is not False:
        raise ValueError('Geographic restriction')
    restrict = await session.read(Call('/auth/ban-status/closed-only'))
    closed = restrict.get('closed_only')
    if type(closed) is not bool or (closed and req.side == 'buy'):
        raise ValueError('Account restriction')
    sell = req.side == 'sell'
    funds = await read.balance(
        session,
        read.GetBalance(
            signer=req.signer,
            signature_type=req.signature_type,
            symbol=req.symbol if sell else None,
            outcome=req.outcome if sell else None,
        ),
    )
    domain = row(data['domain'])
    target = text(domain['verifyingContract']).lower()
    allowed = int(read.uint(row(funds['allowances']).get(target)))
    amount = int(read.uint(row(data['message'])['makerAmount']))
    if int(read.uint(funds['balance'])) < amount or allowed < (1 if sell else amount):
        raise ValueError('Insufficient balance or allowance')


def cancel_receipt(data: Row, oid: str) -> Row:
    if data.get('error') or data.get('errorMsg'):
        return {}
    ok, bad = data.get('canceled'), data.get('not_canceled')
    if ok == [oid] and bad == {}:
        return {'status': 'accepted', 'orderId': oid, 'state': 'canceled'}
    if (
        ok == []
        and isinstance(bad, dict)
        and set(bad) == {oid}
        and isinstance(bad[oid], str)
        and bad[oid]
    ):
        return {'status': 'rejected', 'orderId': oid}
    return {}


def receipt(code: int, body: object, oid: str, *, cancel: bool) -> Row:
    data = row(body)
    if cancel and code == 200:
        return cancel_receipt(data, oid)
    reason = data.get('error') or data.get('errorMsg')
    if reason:
        if (
            isinstance(reason, str)
            and (code in (400, 401, 403, 422) or (code == 200 and data.get('success') is False))
            and not any(
                v in reason.lower() for v in ('duplicate', 'already exists', 'already placed')
            )
            and not data.get('orderID')
            and not data.get('tradeIDs')
            and data.get('success') is not True
        ):
            return {'status': 'rejected', 'orderId': oid}
        return {}
    if (
        code != 200
        or data.get('success') is not True
        or data.get('orderID') != oid
        or data.get('status') not in ('live', 'delayed', 'matched', 'unmatched')
    ):
        return {}
    ids = data.get('tradeIDs', [])
    if (
        not isinstance(ids, list)
        or any(not isinstance(v, str) or not v for v in ids)
        or len(ids) != len(set(ids))
    ):
        return {}
    return fields(data, 'makingAmount takingAmount') | {
        'status': 'accepted',
        'orderId': oid,
        'state': data['status'],
        'tradeIds': ids,
    }


async def authorize(req: PlaceOrder | CancelOrder, plan: Row) -> Send:
    session = Session.load(req.signer)
    if isinstance(req, CancelOrder):
        oid = read.order_id(req.order_id)
        current = await read.lookup(session, req, await market.resolve(req.symbol))
        if current.get('state') != 'LIVE':
            raise ValueError('Order is not resting')
        call = Call('/order', method='DELETE', payload={'orderID': oid})
    else:
        data = row(plan['typedData'])
        oid = order.digest(data)
        await preflight(session, req, data)
        signed = order.authorize(req, data)
        order.check_expiry(req)
        call = Call('/order', method='POST', payload=order.payload(req, data, session.key, signed))

    async def send() -> Row:
        code, body = await session.send(call)
        return receipt(code, body, oid, cancel=isinstance(req, CancelOrder))

    return send
