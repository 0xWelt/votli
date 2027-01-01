"""Per-product HyperCore action vectors. A batch has one external signature."""

from decimal import Decimal
from typing import TYPE_CHECKING, ClassVar, Literal

from pydantic import Field

from votli.core.errors import UnsupportedError
from votli.core.rest import one, row, rows, text
from votli.core.values import number, positive
from votli.exchanges.hyperliquid import read, trade
from votli.exchanges.hyperliquid.client import info
from votli.products.native import batch_result


if TYPE_CHECKING:
    from votli.core import models as m
    from votli.core.values import Row
    from votli.products.native import Send


class CancelOrder(trade.CancelOrder):
    """Cancel one order or a group of the same asset by one kind of identifier."""

    execution: ClassVar[m.Execution] = 'single_or_batch'
    order_ids: tuple[str, ...] | None = Field(
        default=None, min_length=2, description='Space-separated numeric order IDs'
    )
    client_ids: tuple[read.ClientId, ...] | None = Field(
        default=None, min_length=2, description='Space-separated 16-byte client IDs'
    )

    @property
    def many(self) -> bool:
        return self.order_ids is not None or self.client_ids is not None

    def check_reference(self) -> None:
        if not self.many:
            super().check_reference()
            return
        if self.order_id or self.client_id or (self.order_ids and self.client_ids):
            raise ValueError('Use a single reference type')
        targets = self.targets()
        if len({target.oid for target in targets}) != len(targets):
            raise ValueError('Duplicate cancellation target')

    def targets(self) -> list[trade.CancelOrder]:
        base = self.model_dump(
            exclude={'order_ids', 'client_ids', 'order_id', 'client_id', 'submit', 'check'}
        )
        field = 'order_id' if self.order_ids else 'client_id'
        return [
            trade.CancelOrder.model_validate(base | {field: key})
            for key in self.order_ids or self.client_ids or ()
        ]


def rejected(value: object) -> bool:
    return (
        isinstance(value, dict)
        and set(value) == {'error'}
        and isinstance(value['error'], str)
        and bool(value['error'])
    )


def statuses(code: int, reply: Row, kind: str, count: int) -> list[object]:
    if code != 200:
        raise ValueError('Unverified Hyperliquid status')
    if (
        reply.get('status') == 'err'
        and isinstance(reply.get('response'), str)
        and reply['response']
    ):
        return [{'error': 'rejected'}] * count
    response = row(reply.get('response'))
    if reply.get('status') != 'ok' or response.get('type') != kind:
        raise ValueError('Unexpected action response')
    states = row(response.get('data')).get('statuses')
    if not isinstance(states, list) or not states:
        raise ValueError('Missing action results')
    if len(states) == 1 and rejected(states[0]):
        return states * count
    if len(states) != count:
        raise ValueError('Incomplete action results')
    return states


async def prepare(req: CancelOrder, *, cash: bool) -> Row:
    spec = await trade.resolve(req, cash=cash)
    targets = req.targets()
    if req.order_ids:
        action: Row = {
            'type': 'cancel',
            'cancels': [{'a': req.asset_id, 'o': r.oid} for r in targets],
        }
    else:
        action = {
            'type': 'cancelByCloid',
            'cancels': [{'asset': req.asset_id, 'cloid': r.oid} for r in targets],
        }
    product = 'spot' if cash else 'usdc_perpetual'
    return trade.packet(req, action, spec is not None) | {
        'lookups': [trade.lookup(r, product) for r in targets]
    }


async def authorize(req: CancelOrder, plan: Row) -> Send:
    targets = req.targets()
    for target in targets:
        current = await read.order(target)
        if current.get('nativeStatus') not in ('open', 'triggered'):
            raise ValueError('No matching active order')

    def report(code: int, reply: Row) -> Row:
        states = statuses(code, reply, 'cancel', len(targets))
        results: list[Row] = []
        for target, state in zip(targets, states, strict=True):
            result = (
                'accepted' if state == 'success' else 'rejected' if rejected(state) else 'unknown'
            )
            results.append({'status': result, 'reference': str(target.oid)})
        return batch_result(results)

    return await trade.signed_send(req, plan, report)


class PlaceBatchOrders(trade.Action):
    """One native group of ordinary limits. IOC always has a price bound."""

    execution: ClassVar[m.Execution] = 'native_batch'
    side: Literal['buy', 'sell']
    unit: Literal['base']
    reduce_only: bool = False
    time_in_force: Literal['gtc', 'ioc', 'alo'] = 'gtc'
    order: tuple[tuple[str, ...], ...] = Field(
        min_length=2,
        description='Repeat PRICE SIZE [CLIENT_ID] with optional unique 16-byte client IDs.',
    )

    def legs(self) -> list[trade.PlaceOrder]:
        base = self.model_dump(exclude={'submit', 'check', 'order'})
        legs = []
        for fields in self.order:
            if len(fields) not in (2, 3):
                raise ValueError('Expected price, size and optional client ID')
            legs.append(
                trade.PlaceOrder(
                    **base,
                    price=fields[0],
                    quantity=fields[1],
                    client_id=fields[2] if len(fields) == 3 else None,
                )
            )
        clients = [leg.client_id.lower() for leg in legs if leg.client_id]
        if len(set(clients)) != len(clients):
            raise ValueError('Duplicate client ID')
        return legs


async def placement(req: PlaceBatchOrders, *, cash: bool) -> Row:
    if req.reduce_only and cash:
        raise UnsupportedError('Spot has no reduce-only flag', capability='reduce_only')
    legs = req.legs()
    spec = await trade.resolve(req, cash=cash)
    action: Row = {
        'type': 'order',
        'orders': [trade.limit(leg, spec) for leg in legs],
        'grouping': 'na',
    }
    product = 'spot' if cash else 'usdc_perpetual'
    return trade.packet(req, action, spec is not None) | {
        'lookups': [trade.lookup(leg, product) for leg in legs],
        'warning': 'Verify every row and fill before any further action. Never replay the batch.',
    }


async def closing_size(req: trade.Action, side: str, total: Decimal, opened: list[Row]) -> None:
    account = row(await info('clearinghouseState', user=req.address))
    position = one(rows(read.positions(account, req.symbol)['data']))
    size = Decimal(text(position['szi']))
    if not size or (size > 0) != (side == 'sell'):
        raise ValueError('Wrong direction for Hyperliquid reduction')
    available = abs(size)
    for item in opened:
        if item['side'] == ('A' if side == 'sell' else 'B'):
            available -= number(item['sz'])
    if total > available:
        raise ValueError('Insufficient unreserved exposure')


def orders_report(legs: list[trade.PlaceOrder], code: int, reply: Row) -> Row:
    states = statuses(code, reply, 'order', len(legs))
    results: list[Row] = []
    seen = set()
    for leg, state in zip(legs, states, strict=True):
        result: Row = {'status': 'unknown'}
        if leg.client_id:
            result['clientId'] = leg.client_id.lower()
        if rejected(state):
            result['status'] = 'rejected'
        else:
            try:
                result.update(trade.order_receipt(leg, row(state)))
            except ValueError:
                pass
        if (key := result.get('orderId')) is not None:
            if key in seen:
                return {}
            seen.add(key)
        results.append(result)
    return batch_result(results)


async def place(req: PlaceBatchOrders, plan: Row) -> Send:
    legs = req.legs()
    clients = {leg.client_id.lower() for leg in legs if leg.client_id}
    if clients or req.reduce_only:
        query = read.GetOpenOrders(address=req.address, symbol=req.symbol)
        opened = rows((await read.orders(query))['data'])
        if any(item.get('clientId') in clients for item in opened):
            raise ValueError('Client ID already open')
        if req.reduce_only:
            total = sum((positive(leg.quantity) for leg in legs), Decimal(0))
            await closing_size(req, req.side, total, opened)
    return await trade.signed_send(req, plan, lambda code, reply: orders_report(legs, code, reply))
