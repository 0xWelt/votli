"""Spot strategies with a separate venue identifier and lookup route."""

import asyncio
from shlex import quote
from typing import TYPE_CHECKING

from votli.auth.terminal import require_terminal
from votli.core.errors import RejectedError
from votli.core.events import emit, receipt_exit
from votli.core.rest import one, text
from votli.products.receipts import Ack
from votli.products.spot import models as s


if TYPE_CHECKING:
    from votli.core.values import Row
    from votli.products.spot.base import Spot


def validate(venue: Spot, req: s.AlgoQuery | s.CancelAlgoOrder) -> None:
    if isinstance(req, s.GetOpenAlgoOrders):
        return
    if isinstance(req, s.GetAlgoOrder):
        if (req.algo_id is None) == (req.algo_client_id is None):
            raise ValueError('Specify one cash strategy reference')
        if req.algo_client_id is not None:
            venue.validate_client(req.algo_client_id)
    if req.algo_id is not None:
        venue.validate_algo_id(req.algo_id)


async def read(venue: Spot, req: s.AlgoQuery) -> Row:
    items = await venue.algo_orders(req)
    ids: set[str] = set()
    for item in items:
        oid = venue.validate_algo_id(text(item.get('algoId')))
        if oid in ids or item.get('instId') != req.symbol or item.get('algoType') != req.algo_type:
            raise ValueError('Cash strategy scope mismatch')
        ids.add(oid)
    output: Row = {'instId': req.symbol, 'algoType': req.algo_type, 'data': items}
    if isinstance(req, s.GetAlgoOrder):
        item = one(items)
        if (req.algo_id and req.algo_id != item.get('algoId')) or (
            req.algo_client_id and req.algo_client_id != item.get('algoClOrdId')
        ):
            raise ValueError('Unexpected strategy reference')
    else:
        if len(items) > req.limit or any(
            i.get('state') not in ('live', 'triggering') for i in items
        ):
            raise ValueError('Unexpected active cash strategies')
        output['possiblyTruncated'] = len(items) == req.limit
    return output


def report(
    venue: Spot,
    symbol: str,
    kind: str,
    ack: Ack,
    *,
    client: str | None = None,
    cancel_id: str | None = None,
) -> int:
    prefix = f'vt --venue {venue.name} --product spot trade'
    suffix = f'--symbol {quote(symbol)} --algo-type {kind}'
    if cancel_id and ack.status == 'accepted' and ack.order_id != cancel_id:
        ack = Ack()
    oid = cancel_id or ack.order_id
    if cancel_id and not venue.capabilities.supports(s.GetAlgoOrder):
        lookup = f'{prefix} get-open-orders --symbol {quote(symbol)}'
    elif oid:
        lookup = f'{prefix} get-algo-order {suffix} --algo-id {oid}'
    elif client and venue.capabilities.algo_client_lookup:
        lookup = f'{prefix} get-algo-order {suffix} --algo-client-id {client}'
    else:
        lookup = f'{prefix} get-open-algo-orders {suffix}'
    emit(
        instId=symbol,
        algoType=kind,
        algoId=oid,
        algoClOrdId=client if venue.capabilities.algo_client_lookup else None,
        status=ack.status,
        code=ack.code,
        lookup=lookup,
        **venue.group_fields(symbol, ack),
        **({'protectionVerified': False} if cancel_id is None else {}),
        warning='Check the strategy and resulting orders separately. Absence from open orders is inconclusive. Never resubmit an unknown outcome.',
    )
    return receipt_exit(ack.status)


async def cancel(venue: Spot, req: s.CancelAlgoOrder) -> int:
    if req.submit:
        require_terminal()
    if req.submit or req.check:
        (await venue.instrument(req.symbol)).require_order_rules()
    plan: Row = {
        'scope': 'cash',
        'instId': req.symbol,
        'algoType': req.algo_type,
        'algoId': req.algo_id,
        'environment': 'live' if req.submit else 'public' if req.check else 'offline',
        'productChecked': req.submit or req.check,
    }
    if req.submit:
        venue.authorize()
        item = await venue.active_algo(req)
        if item.get('state') != 'live':
            raise ValueError('Expected an active cash strategy')
        plan['current'] = item
    emit(**plan, status='preview')
    if not req.submit:
        return 0
    require_terminal()
    try:
        ack = await venue.cancel_algo(req, item)
    except asyncio.CancelledError:
        report(venue, req.symbol, req.algo_type, Ack(), cancel_id=req.algo_id)
        raise
    except (
        ValueError,
        KeyError,
        RejectedError,
        OSError,
        EOFError,
        TypeError,
        ArithmeticError,
        IndexError,
        KeyboardInterrupt,
    ):
        ack = Ack()
    return report(venue, req.symbol, req.algo_type, ack, cancel_id=req.algo_id)
