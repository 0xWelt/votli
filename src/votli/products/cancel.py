"""Single native cancellation by symbol. Observe the same scope before and after."""

import asyncio
from abc import ABC, abstractmethod
from shlex import quote as shell_quote
from typing import TYPE_CHECKING

from votli.auth.terminal import require_terminal
from votli.core.errors import RejectedError
from votli.core.events import emit, receipt_exit
from votli.products.market.expiry import active
from votli.products.receipts import trade_prefix


if TYPE_CHECKING:
    from votli.core import models as m
    from votli.core.values import Row
    from votli.products.derivatives.base import Derivative
    from votli.products.spot.base import Spot


class CancelAll(ABC):
    def __init__(self, req: m.CancelAllOrders):
        self.kind = req.order_kind
        self.symbol = req.symbol

    @abstractmethod
    async def pending(self) -> tuple[list[str], bool]: ...

    @abstractmethod
    async def send(self) -> str: ...

    async def snapshot(self) -> Row:
        ids, capped = await self.pending()
        if len(ids) != len(set(ids)) or (capped and not ids):
            raise ValueError('Invalid open order snapshot')
        return {'count': len(ids), 'orderIds': ids, 'possiblyTruncated': capped}


async def cancel_all(venue: Derivative | Spot, req: m.CancelAllOrders) -> int:
    kind = req.order_kind
    follow = {
        'ordinary': 'get-open-orders --ordinary-only',
        'trigger': 'get-open-algo-orders --trigger',
        'algo': 'get-open-algo-orders',
        'tp-sl': 'get-open-algo-orders',
        'all': 'get-open-orders',
    }
    if venue.product == 'spot':
        follow['ordinary'] = 'get-open-orders'
    plan: Row = {
        'venue': venue.name,
        'action': req.operation,
        'instId': req.symbol,
        'scope': 'symbol',
        'orderKind': kind,
        'warning': 'Includes matching orders arriving before processing. Protection may be lost. Check fills and positions. Never automatically retry.',
        'lookup': f'{trade_prefix(venue.name, venue.product)} {follow[kind]} --symbol {shell_quote(req.symbol)}',
        'productChecked': req.submit or req.check,
    }
    if req.submit or req.check:
        spec = await venue.market.get_instrument(req.symbol)
        if validate := getattr(spec, 'require_order_rules', None):
            validate()
    if not req.submit:
        emit(**plan, status='preview')
        return 0
    require_terminal()
    api = venue.cancellation(req)
    before = await api.snapshot()
    if not before['count']:
        emit(**plan, status='unchanged', before=before, scopeEmpty=True)
        return 0
    require_terminal()
    if (deadline := getattr(spec, 'expires_at', None)) is not None:
        active(deadline)
    emit(**plan, status='preview', before=before)
    status = 'unknown'
    after: Row | None = None
    try:
        status = await api.send()
        if status in ('accepted', 'partial'):
            after = await api.snapshot()
            if status == 'accepted' and after['count']:
                status = 'unknown'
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
        status = 'unknown'
    emit(
        **plan,
        status=status,
        after=after,
        scopeEmpty=not after['count'] if after is not None else None,
    )
    return receipt_exit(status)
