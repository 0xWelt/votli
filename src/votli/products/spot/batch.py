"""Compose one native cash batch. Never split the write or replay a missing receipt."""

import asyncio
from typing import TYPE_CHECKING

from votli.auth.terminal import require_terminal
from votli.core.errors import RejectedError
from votli.core.events import emit
from votli.core.rest import text
from votli.products.receipts import Ack, OrderRef, report_orders
from votli.products.spot import models as s


if TYPE_CHECKING:
    from votli.core.values import Row
    from votli.products.spot.base import Spot


REPLACEMENT = 'The venue cancels and replaces in one request. The old order can be canceled even if replacement fails. Verify both orders and cumulative fills. Do not retry automatically.'


def validate(venue: Spot, req: s.Batch) -> None:
    if isinstance(req, s.PlaceBatchOrders):
        for item in req.rows():
            item.validate_order()
        return
    if isinstance(req, s.AmendBatchOrders):
        ids = []
        for change in req.changes():
            change.validate_change()
            ids.append(change.order_id)
    else:
        ids = list(req.order_ids)
    if not ids or len(set(ids)) != len(ids):
        raise ValueError('Specify distinct cash order IDs')
    for oid in ids:
        venue.validate_id(oid)


def validate_sizes(spec: s.Instrument, req: s.Batch) -> None:
    if isinstance(req, s.PlaceBatchOrders):
        for order in req.rows():
            spec.validate_order(order)
    elif isinstance(req, s.AmendBatchOrders):
        for change in req.changes():
            spec.validate_amend(change)
    else:
        spec.require_order_rules()


async def amendments(
    venue: Spot, req: s.AmendBatchOrders, spec: s.Instrument | None
) -> tuple[list[OrderRef], list[Row]]:
    legs: list[OrderRef] = []
    bodies: list[Row] = []
    clients: set[str] = set()
    originals = set()
    for change in req.changes():
        if req.submit and bodies and venue.batch_read_delay:
            await asyncio.sleep(venue.batch_read_delay)
        current = await venue.check_change(spec, change) if spec and req.submit else None
        payload = venue.amendment(change, current)
        client = None
        if venue.capabilities.amend_replaces_order:
            client = venue.validate_client(text(venue.replacement_client(payload, current)))
            if current:
                originals.add(current.get('clOrdId'))
            clients.add(client)
        legs.append(OrderRef(order_id=change.order_id, client_id=client))
        bodies.append(payload)
    if clients and (len(clients) != len(legs) or not clients.isdisjoint(originals)):
        raise ValueError('Replacement client IDs must be fresh')
    return legs, bodies


def consistent(legs: list[OrderRef], acks: list[Ack], *, replaces: bool) -> bool:
    originals = {leg.order_id for leg in legs}
    for leg, ack in zip(legs, acks, strict=True):
        if ack.status != 'accepted':
            continue
        if not ack.order_id:
            return False
        if replaces:
            if ack.order_id in originals:
                return False
        elif leg.order_id and ack.order_id != leg.order_id:
            return False
    return True


async def prepare(venue: Spot, req: s.Batch) -> tuple[list[OrderRef], list[Row]]:
    if req.submit:
        require_terminal()
    spec = await venue.instrument(req.symbol) if req.submit or req.check else None
    if spec:
        validate_sizes(spec, req)
    if req.submit:
        await venue.prepare_batch(req)
    legs: list[OrderRef] = []
    bodies: list[Row] = []
    if isinstance(req, s.PlaceBatchOrders):
        for order in req.rows():
            client = venue.validate_client(venue.new_id())
            legs.append(OrderRef(client_id=client))
            bodies.append(venue.payload(order, client))
        if len({i.client_id for i in legs}) != len(legs):
            raise ValueError('Repeated cash order client ID')
    elif isinstance(req, s.AmendBatchOrders):
        return await amendments(venue, req, spec)
    else:
        if req.submit:
            await venue.check_cancellations(req)
        for oid in req.order_ids:
            legs.append(OrderRef(order_id=oid))
            bodies.append(venue.cancel_payload(req.symbol, oid))
    return legs, bodies


async def run(venue: Spot, req: s.Batch) -> int:
    legs, bodies = await prepare(venue, req)
    replacing = isinstance(req, s.AmendBatchOrders) and venue.capabilities.amend_replaces_order
    emit(
        instId=req.symbol,
        scope='cash',
        quantityUnit='base',
        status='preview',
        environment='live' if req.submit else 'public' if req.check else 'offline',
        productChecked=req.submit or req.check,
        orders=bodies,
        amendReplacesOrder=replacing,
        warning=REPLACEMENT
        if replacing
        else 'One native batch can have mixed outcomes. Verify each order separately.',
    )
    if not req.submit:
        return 0
    require_terminal()

    def report(acks: list[Ack]) -> int:
        return report_orders(
            legs,
            [a if a.status == 'accepted' else Ack(a.status, code=a.code) for a in acks],
            venue=venue.name,
            product=venue.product,
            action=req.operation,
            symbol=req.symbol,
        )

    try:
        acks = await venue.submit_batch(req, legs, bodies)
        if not consistent(legs, acks, replaces=replacing):
            return report([])
    except asyncio.CancelledError:
        report([])
        raise
    except (
        RejectedError,
        ValueError,
        TypeError,
        IndexError,
        KeyError,
        OSError,
        ArithmeticError,
        EOFError,
        KeyboardInterrupt,
    ):
        acks = []
    return report(acks)


def identify(legs: list[OrderRef], results: dict[str, Ack], *, anonymous: int = 0) -> list[Ack]:
    """Pair unique receipts by reference. Attribute unnamed failures only by exact exclusion."""
    targets = [text(leg.client_id or leg.order_id) for leg in legs]
    if (
        len(set(targets)) != len(targets)
        or not results.keys() <= set(targets)
        or len(results) + anonymous > len(targets)
    ):
        return []
    missing = Ack('rejected') if anonymous and len(results) + anonymous == len(targets) else Ack()
    return [results.get(key, missing) for key in targets]
