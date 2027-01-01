"""One native parent per submission. Never synthesize or resubmit child orders."""

import asyncio
import time
from abc import abstractmethod
from shlex import quote
from typing import TYPE_CHECKING

from votli.auth.terminal import require_terminal
from votli.core.errors import RejectedError, UnsupportedError
from votli.core.events import emit, receipt_exit
from votli.core.rest import text
from votli.core.values import Row, positive
from votli.products.receipts import trade_prefix
from votli.products.strategies import GetStrategy, Managed, Placement, PlaceTwapOrder, Twap


if TYPE_CHECKING:
    from votli.products.derivatives.base import Derivative
    from votli.products.derivatives.models import Instrument as Contract
    from votli.products.spot.base import Spot
    from votli.products.spot.models import Instrument as Cash


class Execution[T: Placement = PlaceTwapOrder](Managed):
    twap: Twap
    client_ref: str | None = None

    def verify_parent(self, req: T, current: Row) -> None:
        if (
            current['type'] != req.kind
            or text(current['side']).lower() != req.side
            or positive(current['quantity']) != positive(req.quantity)
        ):
            raise ValueError('Strategy terms do not match')

    @abstractmethod
    def payload(self, req: T) -> Row: ...

    @abstractmethod
    async def check(self, req: T, spec: Contract | Cash) -> Row: ...

    @abstractmethod
    async def authorize(self, req: T, payload: Row) -> None: ...

    @abstractmethod
    async def create(self, payload: Row) -> Row: ...


def expiry(req: PlaceTwapOrder, deadline: int | None, buffer: int = 0) -> None:
    if (
        deadline is not None
        and time.time_ns() // 1_000_000 + (req.duration + buffer) * 1000 >= deadline
    ):
        raise ValueError('Strategy too close to delivery')


async def verify(
    venue: Derivative | Spot, api: Execution[Placement], req: Placement
) -> tuple[Contract | Cash, Row]:
    spec = await venue.market.get_instrument(req.symbol)
    if spec.symbol != req.symbol or spec.product != api.product or spec.venue != api.venue:
        raise ValueError('Unexpected strategy instrument')
    qty = positive(req.quantity)
    if spec.minimum is None or qty < spec.minimum or qty % spec.step:
        raise ValueError('Invalid strategy quantity')
    if req.price is not None and spec.price_tick and positive(req.price) % spec.price_tick:
        raise ValueError('Invalid strategy limit')
    if isinstance(req, PlaceTwapOrder):
        expiry(req, getattr(spec, 'expires_at', None))
    return spec, await api.check(req, spec)


async def dispatch(api: Execution[Placement], req: Placement, payload: Row, plan: Row) -> int:
    prefix = trade_prefix(api.venue, api.product)
    lookup = f'{prefix} get-strategy --symbol {quote(req.symbol)}'
    result: Row = {'status': 'unknown', 'lookup': plan['lookup'], 'executionVerified': False}
    try:
        ack = await api.create(payload)
        result['ack'] = ack
        if ack.get('status') == 'rejected':
            result['status'] = 'rejected'
        elif ack.get('status') == 'accepted':
            sid = ack.get('strategyId')
            ref = (
                GetStrategy(symbol=req.symbol, strategy_id=api.validate_id(text(sid)))
                if sid
                else GetStrategy(
                    symbol=req.symbol, strategy_client_id=text(ack.get('strategyClientId'))
                )
            )
            if ref.strategy_id:
                result['lookup'] = lookup + ' --strategy-id ' + quote(ref.strategy_id)
            current = await api.current(ref)
            api.verify_parent(req, current)
            if (sid and current['strategyId'] != sid) or (
                'strategyClientId' in ack
                and current.get('strategyClientId') != ack['strategyClientId']
            ):
                raise ValueError('Strategy identity mismatch')
            actual = api.validate_id(text(current['strategyId']))
            result.update(
                status='accepted',
                strategyId=actual,
                parent=current,
                lookup=lookup + ' --strategy-id ' + quote(actual),
            )
    except (
        ValueError,
        TypeError,
        ArithmeticError,
        KeyError,
        IndexError,
        RejectedError,
        OSError,
        EOFError,
        KeyboardInterrupt,
        asyncio.CancelledError,
    ):
        result['status'] = 'unknown'
    emit(**(plan | result))
    return receipt_exit(result['status'])


async def place(venue: Derivative | Spot, api: Managed, req: Placement) -> int:
    if not isinstance(api, Execution):
        raise UnsupportedError('No verified strategy creation path')
    payload = api.payload(req)
    prefix = trade_prefix(api.venue, api.product)
    symbol = quote(req.symbol)
    lookup = (
        f'{prefix} get-strategy --symbol {symbol} --strategy-client-id ' + quote(api.client_ref)
        if api.client_ref
        else f'{prefix} get-strategies --symbol {symbol} --strategy-type {req.kind}'
    )
    plan: Row = {
        'venue': api.venue,
        'action': req.operation,
        'instId': req.symbol,
        'type': req.kind,
        'order': payload,
        'productChecked': req.submit or req.check,
        'lookup': lookup,
        'quantityUnit': req.unit,
        **(
            {'durationSeconds': req.duration}
            if isinstance(req, PlaceTwapOrder)
            else {'pricing': 'fixed', 'makerOnlyGuaranteed': False}
        ),
        'warning': 'Native execution can stop early or fill partially. Reconcile the parent, children and fees. Never replay an uncertain submission.',
    }
    if req.position_side:
        plan.update(
            positionSide=req.position_side,
            positionMode=req.position_mode,
            marginMode=req.margin_mode,
            effect='close' if req.closing else 'open',
            attachedProtection='none',
        )
    if not req.submit:
        if req.check:
            _, plan['terms'] = await verify(venue, api, req)
        emit(**plan, status='preview')
        return 0
    require_terminal()
    spec, _ = await verify(venue, api, req)
    start = time.monotonic()
    await api.authorize(req, payload)
    fresh, plan['terms'] = await verify(venue, api, req)
    if spec != fresh or time.monotonic() - start > 10:
        raise ValueError('Stale execution strategy check')
    require_terminal()
    emit(**plan, status='preview')
    return await dispatch(api, req, payload, plan)
