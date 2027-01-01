"""Per-product HyperCore action vectors. A batch has one external signature."""

from typing import TYPE_CHECKING, ClassVar

from pydantic import Field

from votli.core.rest import row
from votli.exchanges.hyperliquid import read, trade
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
