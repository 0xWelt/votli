"""One CLOB request, a separate EIP-712 order and lookup for each leg."""

from typing import TYPE_CHECKING, ClassVar

from pydantic import Field

from votli.core.rest import Call, row, rows
from votli.core.values import Row, number, positive
from votli.exchanges.polymarket import market, order, read, trade
from votli.exchanges.polymarket.auth import Session
from votli.exchanges.polymarket.order import PlaceOrder
from votli.products.native import batch_result


if TYPE_CHECKING:
    from votli.core import models as m
    from votli.products.native import Send

MAX_ORDERS = 15


class PlaceBatchOrders(order.Policy):
    """Sign and post one batch for one Gamma market, policy and funding account."""

    execution: ClassVar[m.Execution] = 'native_batch'
    order: tuple[tuple[str, ...], ...] = Field(
        min_length=2,
        max_length=MAX_ORDERS,
        description='Repeat OUTCOME_ID PRICE QUANTITY. Each row needs an external signature.',
    )

    def legs(self) -> list[PlaceOrder]:
        common = self.model_dump(exclude={'order', 'check', 'submit'})
        legs = [
            PlaceOrder(**common, outcome=outcome, price=price, quantity=quantity)
            for outcome, price, quantity in self.order
        ]
        for leg in legs:
            order.validate(leg)
        return legs


async def prepare(req: PlaceBatchOrders) -> Row:
    legs = req.legs()
    plan = req.model_dump(mode='json', exclude={'submit', 'check', 'order'})
    plan.update(
        orders=[{'outcome': i.outcome, 'price': i.price, 'quantity': i.quantity} for i in legs],
        instrumentChecked=False,
        warning='Parallel CLOB processing. Check every order hash, fills and settlement. Do not replay.',
    )
    if req.expiration:
        plan['effectiveExpiry'] = req.expiration - 60
    if not (req.check or req.submit):
        return plan
    info = await market.resolve(req.symbol)
    books: dict[str, Row] = {}
    payloads = []
    ids = []
    lookups = []
    for leg in legs:
        if leg.outcome not in books:
            query = market.GetOrderBook(symbol=req.symbol, outcome=leg.outcome, limit=1)
            books[leg.outcome] = await market.scoped_book(query, info, trading=True)
        typed = order.typed(leg, books[leg.outcome])
        digest = order.digest(typed)
        if digest in ids:
            raise ValueError('Duplicate signed order terms')
        payloads.append(typed)
        ids.append(digest)
        lookups.append(trade.lookup(leg, digest))
    return plan | {
        'books': books,
        'typedData': payloads,
        'orderIds': ids,
        'lookups': lookups,
        'instrumentChecked': True,
    }


async def preflight(
    session: Session, req: PlaceBatchOrders, legs: list[PlaceOrder], messages: list[Row]
) -> None:
    await trade.permissions(session, req)
    funding: dict[str, tuple[PlaceOrder, Row, int]] = {}
    for leg, typed in zip(legs, messages, strict=True):
        key = leg.outcome if leg.side == 'sell' else 'collateral'
        amount = int(read.uint(row(typed['message'])['makerAmount']))
        if key in funding:
            _, prev, total = funding[key]
            if prev['domain'] != typed['domain']:
                raise ValueError('Conflicting exchange domains')
            amount += total
        funding[key] = (leg, typed, amount)
    for leg, typed, amount in funding.values():
        await trade.funds_for(session, leg, typed, amount)


async def reconcile(
    session: Session, leg: PlaceOrder, oid: str, reply: Row, info: market.Instrument
) -> Row:
    ack = trade.receipt(200, reply, oid, cancel=False)
    if ack.get('status') != 'accepted':
        return ack
    query = read.GetOrder(symbol=leg.symbol, signer=leg.signer, maker=leg.maker, order_id=oid)
    record = await read.lookup(session, query, info)
    if (
        record.get('outcome') != leg.outcome
        or record.get('side') != leg.side.upper()
        or positive(record.get('price')) != positive(leg.price)
    ):
        return {}
    total = positive(record['original_size'])
    done = number(record['size_matched'])
    if leg.unit == 'share' and total != positive(leg.quantity):
        return {}
    if (
        record['state'] not in ('LIVE', 'MATCHED', 'DELAYED', 'UNMATCHED', 'CANCELED')
        or (record['state'] == 'CANCELED' and not done)
        or (ack.get('state') == 'matched' and not done)
        or (record['state'] == 'MATCHED' and not done)
        or (record['state'] == 'LIVE' and (done == total or leg.order_type == 'market'))
    ):
        return {}
    if 0 < done < total:
        ack['status'] = 'partial' if leg.time_in_force != 'fok' else 'unknown'
    return ack | {
        'matchedSize': record['size_matched'],
        'unmatchedSize': record['unmatchedSize'],
        'orderState': record['state'],
        'settlementVerified': False,
    }


async def authorize(req: PlaceBatchOrders, plan: Row) -> Send:
    session = Session.load(req.signer)
    legs = req.legs()
    messages = rows(plan['typedData'])
    ids = [order.digest(i) for i in messages]
    if ids != plan['orderIds'] or len(set(ids)) != len(legs):
        raise ValueError('Order IDs changed')
    await preflight(session, req, legs, messages)
    info = await market.resolve(req.symbol)
    for leg in legs:
        depth = row(row(plan['books'])[leg.outcome])
        if (
            info.condition_id != depth['conditionId']
            or info.version != depth['version']
            or info.closed
            or not info.active
            or info.accepting_orders is not True
            or info.enable_order_book is not True
            or info.resolution == 'resolved'
            or (info.version == 'v1' and info.neg_risk is not depth['negativeRisk'])
        ):
            raise ValueError('Market changed during authorization')
        info.select(leg.outcome)
    payload = [
        order.payload(leg, typed, session.key, order.authorize(leg, typed))
        for leg, typed in zip(legs, messages, strict=True)
    ]
    for leg in legs:
        order.check_expiry(leg)
    call = Call('/orders', method='POST', payload=payload)

    async def send() -> Row:
        code, raw = await session.send(call)
        if code != 200 or not isinstance(raw, list) or len(raw) != len(legs):
            return {}
        results = []
        for leg, oid, reply in zip(legs, ids, raw, strict=True):
            item: Row = {'status': 'unknown', 'orderId': oid, 'outcome': leg.outcome}
            try:
                item.update(await reconcile(session, leg, oid, row(reply), info))
            except ValueError, OSError:
                pass
            results.append(item)
        return batch_result(results)

    return send
