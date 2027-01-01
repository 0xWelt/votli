"""Preview, authorize externally, then send exactly one CLOB order or cancellation."""

from typing import TYPE_CHECKING

from votli.core.rest import Call, fields, row, text
from votli.core.values import number
from votli.exchanges.polymarket import client, market, order, read
from votli.exchanges.polymarket.auth import Session
from votli.exchanges.polymarket.order import CancelOrder, PlaceOrder
from votli.products.native import batch_result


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
        if req.order_ids:
            return plan | {
                'lookups': [lookup(req, oid) for oid in req.ids],
                'warning': 'Verify every result and any concurrent fills. Never resend a batch.',
            }
        return plan | {'lookup': lookup(req, req.ids[0])}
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


async def permissions(session: Session, req: order.Policy) -> None:
    if (await client.get(SITE, '/api/geoblock')).get('blocked') is not False:
        raise ValueError('Geographic restriction')
    restrict = await session.read(Call('/auth/ban-status/closed-only'))
    closed = restrict.get('closed_only')
    if type(closed) is not bool or (closed and req.side == 'buy'):
        raise ValueError('Account restriction')


async def funds_for(session: Session, req: PlaceOrder, data: Row, amount: int) -> None:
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
    if int(read.uint(funds['balance'])) < amount or allowed < (1 if sell else amount):
        raise ValueError('Insufficient balance or allowance')


def cancellations(data: Row, ids: tuple[str, ...]) -> Row:
    if data.get('error') or data.get('errorMsg'):
        return {}
    ok, bad = data.get('canceled'), data.get('not_canceled')
    if not isinstance(ok, list):
        return {}
    success = [read.order_id(key) for key in ok]
    failure = {read.order_id(k): text(v) for k, v in row(bad).items()}
    if (
        len(set(success)) != len(success)
        or len(failure) != len(row(bad))
        or set(success) & failure.keys()
        or not (set(success) | failure.keys()) <= set(ids)
    ):
        return {}
    results = []
    for key in ids:
        result: Row = {'status': 'unknown', 'orderId': key}
        if key in success:
            result.update(status='accepted', state='canceled')
        elif key in failure and not any(
            term in failure[key].lower()
            for term in ('timeout', 'timed out', 'unknown', 'unavailable', 'internal error')
        ):
            result['status'] = 'rejected'
        results.append(result)
    return results[0] if len(ids) == 1 else batch_result(results)


def receipt(code: int, body: object, oid: str, *, cancel: bool) -> Row:
    data = row(body)
    if cancel and code == 200:
        return cancellations(data, (oid,))
    reason = data.get('error') or data.get('errorMsg')
    if reason:
        if (
            isinstance(reason, str)
            and (code in (400, 401, 403, 422) or (code == 200 and data.get('success') is False))
            and not any(
                v in reason.lower()
                for v in (
                    'duplicate',
                    'already exists',
                    'already placed',
                    'timeout',
                    'timed out',
                    'unknown',
                    'unavailable',
                )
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
        info = await market.resolve(req.symbol)
        ids = req.ids
        for target in ids:
            query = read.GetOrder(
                symbol=req.symbol, maker=req.maker, signer=req.signer, order_id=target
            )
            current = await read.lookup(session, query, info)
            if current.get('state') != 'LIVE' or not number(current.get('unmatchedSize')):
                raise ValueError('Order is not resting')
        oid = ids[0]
        call = (
            Call('/orders', method='DELETE', payload=list(ids))
            if req.order_ids
            else Call('/order', method='DELETE', payload={'orderID': oid})
        )
    else:
        data = row(plan['typedData'])
        oid = order.digest(data)
        await permissions(session, req)
        await funds_for(session, req, data, int(read.uint(row(data['message'])['makerAmount'])))
        signed = order.authorize(req, data)
        order.check_expiry(req)
        call = Call('/order', method='POST', payload=order.payload(req, data, session.key, signed))

    async def send() -> Row:
        code, body = await session.send(call)
        if isinstance(req, CancelOrder) and req.order_ids:
            return cancellations(row(body), req.ids) if code == 200 else {}
        return receipt(code, body, oid, cancel=isinstance(req, CancelOrder))

    return send
