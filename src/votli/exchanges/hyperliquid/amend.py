"""HyperCore modifications use a new order and never set always_place."""

from decimal import Decimal
from typing import TYPE_CHECKING, ClassVar, Literal

from pydantic import Field

from votli.core.errors import UnsupportedError
from votli.core.events import emit
from votli.core.rest import row, rows
from votli.core.values import Row, number, positive
from votli.exchanges.hyperliquid import batch, read, trade
from votli.products.native import batch_result


if TYPE_CHECKING:
    from votli.core import models as m
    from votli.products.native import Send


NO_VECTOR = object()


class Terms(trade.Action):
    side: Literal['buy', 'sell']
    unit: Literal['base']
    reduce_only: bool = False
    time_in_force: Literal['alo'] = 'alo'


class AmendOrder(Terms, read.GetOrder):
    """Replace an active limit with a maker-only order and a new client ID."""

    price: str
    quantity: str = Field(description='New remaining size, excluding earlier fills.')
    new_client_id: read.ClientId

    def changes(self) -> list[AmendOrder]:
        return [self]

    def replacement(self) -> trade.PlaceOrder:
        return trade.PlaceOrder(
            **self.model_dump(
                exclude={'order_id', 'client_id', 'new_client_id', 'submit', 'check'}
            ),
            client_id=self.new_client_id,
        )


class AmendBatchOrders(Terms):
    """Modify ordinary limits with independently verifiable new client IDs."""

    execution: ClassVar[m.Execution] = 'native_batch'
    order: tuple[tuple[str, ...], ...] = Field(
        min_length=2, description='Repeat ORDER_ID PRICE REMAINING NEW_CLIENT_ID.'
    )

    def changes(self) -> list[AmendOrder]:
        shared = self.model_dump(exclude={'order', 'submit', 'check'})
        return [
            AmendOrder(**shared, order_id=oid, price=price, quantity=qty, new_client_id=client)
            for oid, price, qty, client in self.order
        ]


Request = AmendOrder | AmendBatchOrders


async def prepare(req: Request, *, cash: bool) -> Row:
    if cash and req.reduce_only:
        raise UnsupportedError('Spot has no reduce-only flag', capability='reduce_only')
    changes = req.changes()
    ids = {item.oid for item in changes}
    clients = {item.new_client_id.lower() for item in changes}
    if len(ids) != len(changes) or len(clients) != len(changes) or clients & ids:
        raise ValueError('Changes require distinct old and fresh client IDs')
    spec = await trade.resolve(req, cash=cash)
    updates = []
    lookups = []
    product = 'spot' if cash else 'usdc_perpetual'
    for change in changes:
        order = change.replacement()
        updates.append({'oid': change.oid, 'order': trade.limit(order, spec)})
        old = trade.CancelOrder(
            symbol=req.symbol,
            asset_id=req.asset_id,
            address=req.address,
            order_id=change.order_id,
            client_id=change.client_id,
        )
        lookups.append(
            {'originalLookup': trade.lookup(old, product), 'lookup': trade.lookup(order, product)}
        )
    # The outer "a" must be absent for the venue's cancel-dependent placement.
    action: Row = (
        {'type': 'modify', **updates[0]}
        if isinstance(req, AmendOrder)
        else {'type': 'batchModify', 'modifies': updates}
    )
    return trade.packet(req, action, spec is not None) | {
        'lookups': lookups,
        'quantityMeaning': 'remaining',
        'alwaysPlace': False,
        'warning': 'Maker-only replacement. Verify the old cancellation and the new ID separately. A failed replacement can leave no order.',
    }


def fresh(change: AmendOrder) -> read.GetOrder:
    return read.GetOrder(
        address=change.address, symbol=change.symbol, client_id=change.new_client_id
    )


def ordinary(change: AmendOrder, item: Row) -> None:
    if (
        item.get('isTrigger') is not False
        or item.get('isPositionTpsl') is not False
        or item.get('hasChildren') is not False
        or item.get('orderType') != 'Limit'
        or item.get('side') != ('B' if change.side == 'buy' else 'A')
        or item.get('reduceOnly') is not change.reduce_only
        or item.get('tif') not in ('Alo', 'Gtc')
    ):
        raise ValueError('Expected an ordinary resting limit with matching side and reduction flag')


async def original(change: AmendOrder) -> Row:
    report = await read.order(change)
    if report.get('nativeStatus') != 'open':
        raise ValueError('Original order is no longer active')
    item = row(report['order'])
    ordinary(change, item)
    positive(item.get('origSz'))
    positive(item.get('sz'))
    positive(item.get('limitPx'))
    if (await read.order(fresh(change))).get('nativeStatus') != 'unknownOid':
        raise ValueError('Replacement client ID is already in use')
    return item


def hints(code: int, reply: Row, count: int) -> Row:
    if (
        code == 200
        and reply.get('status') == 'ok'
        and row(reply.get('response')).get('type') == 'default'
    ):
        return {'states': [NO_VECTOR] * count}
    return {'states': batch.statuses(code, reply, 'order', count)}


async def reconcile(change: AmendOrder, before: Row, state: object) -> Row:
    previous = await read.order(change)
    old = row(previous.get('order'))
    ordinary(change, old)
    if (
        old['orderId'] != before['orderId']
        or positive(old.get('origSz')) != positive(before['origSz'])
        or number(old['sz']) > number(before['sz'])
        or positive(old.get('limitPx')) != positive(before['limitPx'])
        or old.get('clientId') != before.get('clientId')
    ):
        raise ValueError('Original order changed')
    after = await read.order(fresh(change))
    final: Row = {'originalStatus': previous['nativeStatus'], 'originalRemaining': old['sz']}
    if batch.rejected(state):
        if after.get('nativeStatus') == 'unknownOid' and previous['nativeStatus'] in (
            'open',
            'canceled',
        ):
            return final | {'status': 'rejected'}
        return final
    if previous.get('nativeStatus') != 'canceled' or after.get('nativeStatus') not in (
        'open',
        'filled',
    ):
        return final
    new = row(after['order'])
    ordinary(change, new)
    remaining = number(new['sz'])
    if (
        new['orderId'] == old['orderId']
        or new.get('tif') != 'Alo'
        or positive(new.get('origSz')) != positive(change.quantity)
        or positive(new.get('limitPx')) != positive(change.price)
        or bool(remaining) != (after['nativeStatus'] == 'open')
    ):
        return final
    if state is not NO_VECTOR:
        ack = trade.order_receipt(change.replacement(), row(state))
        if ack.get('orderId') != new['orderId'] or (
            ack.get('nativeStatus') == 'filled' and (remaining or ack.get('status') != 'accepted')
        ):
            return final
    partial = 0 < remaining < positive(change.quantity) or number(old['sz']) != number(before['sz'])
    return final | {
        'status': 'partial' if partial else 'accepted',
        'orderId': new['orderId'],
        'remaining': new['sz'],
        'nativeStatus': after['nativeStatus'],
    }


async def authorize(req: Request, plan: Row) -> Send:
    changes = req.changes()
    before = [await original(change) for change in changes]
    if req.reduce_only:
        query = read.GetOpenOrders(address=req.address, symbol=req.symbol)
        orders = rows((await read.orders(query))['data'])
        originals = {item['orderId'] for item in before}
        others = [i for i in orders if i['orderId'] not in originals]
        total = sum(
            (
                max(positive(old['sz']), positive(change.quantity))
                for change, old in zip(changes, before, strict=True)
            ),
            Decimal(0),
        )
        await batch.closing_size(req, req.side, total, others)
    emit(current=before, change=plan['payload'])
    dispatch = await trade.signed_send(
        req, plan, lambda code, reply: hints(code, reply, len(changes))
    )

    async def send() -> Row:
        states = (await dispatch())['states']
        if not isinstance(states, list) or len(states) != len(changes):
            return {}
        results: list[Row] = []
        for change, old, state in zip(changes, before, states, strict=True):
            result: Row = {
                'status': 'unknown',
                'previousOrderId': old['orderId'],
                'clientId': change.new_client_id.lower(),
            }
            try:
                result.update(await reconcile(change, old, state))
            except ValueError, OSError:
                pass
            results.append(result)
        new_ids = [r['orderId'] for r in results if 'orderId' in r]
        if len(set(new_ids)) != len(new_ids) or set(new_ids) & {i['orderId'] for i in before}:
            return {}
        return batch_result(results) if isinstance(req, AmendBatchOrders) else results[0]

    return send
