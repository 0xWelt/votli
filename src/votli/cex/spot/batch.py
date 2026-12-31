"""Compose one native cash batch. Never split the write or replay a missing receipt."""

import asyncio
from typing import TYPE_CHECKING

from votli.cex.orders import Ack, Leg, report_orders
from votli.cex.rest import text
from votli.cex.runtime import RejectedError, emit, require_terminal
from votli.cex.spot import models as s


if TYPE_CHECKING:
    from votli.cex.common import Row
    from votli.cex.spot.base import Spot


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
    if isinstance(req, s.AmendBatchOrders):
        for change in req.changes():
            spec.validate_amend(change)


async def prepare(venue: Spot, req: s.Batch) -> tuple[list[Leg], list[Row]]:
    if req.submit:
        require_terminal()
    spec = await venue.instrument(req.symbol) if req.submit or req.check else None
    if spec:
        validate_sizes(spec, req)
    if req.submit:
        await venue.prepare_batch(req)
    legs: list[Leg] = []
    bodies: list[Row] = []
    if isinstance(req, s.PlaceBatchOrders):
        for order in req.rows():
            client = venue.validate_client(venue.new_id())
            legs.append(Leg(client_id=client))
            bodies.append(venue.payload(order, client))
        if len({i.client_id for i in legs}) != len(legs):
            raise ValueError('Repeated cash order client ID')
    elif isinstance(req, s.AmendBatchOrders):
        for change in req.changes():
            current = await venue.check_change(spec, change) if spec and req.submit else None
            legs.append(Leg(order_id=change.order_id))
            bodies.append(venue.amendment(change, current))
    else:
        for oid in req.order_ids:
            if req.submit:
                await venue.active(req.symbol, oid)
            legs.append(Leg(order_id=oid))
            bodies.append(venue.cancel_payload(req.symbol, oid))
    return legs, bodies


async def run(venue: Spot, req: s.Batch) -> int:
    legs, bodies = await prepare(venue, req)
    emit(
        instId=req.symbol,
        scope='cash',
        quantityUnit='base',
        status='preview',
        environment='live' if req.submit else 'public' if req.check else 'offline',
        productChecked=req.submit or req.check,
        orders=bodies,
        warning='One native batch can have mixed outcomes. Verify each order separately.',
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
        if any(
            ack.status == 'accepted'
            and (not ack.order_id or (leg.order_id and leg.order_id != ack.order_id))
            for leg, ack in zip(legs, acks, strict=True)
        ):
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


def identify(legs: list[Leg], results: dict[str, Ack], *, anonymous: int = 0) -> list[Ack]:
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
