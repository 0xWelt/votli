"""A full close is one native operation, never an order sized from a snapshot."""

import asyncio
from abc import ABC, abstractmethod
from typing import TYPE_CHECKING
from uuid import uuid4

from votli.auth.terminal import require_terminal
from votli.core.errors import RejectedError, UnsupportedError
from votli.core.events import emit, receipt_exit
from votli.products.market.expiry import active
from votli.products.receipts import Ack, venue_prefix


if TYPE_CHECKING:
    from decimal import Decimal

    from votli.core.values import Row
    from votli.products.derivatives import models as dm
    from votli.products.derivatives.base import Derivative


class Close(ABC):
    client_id: str | None
    warning = ''

    def __init__(self, req: dm.ClosePosition):
        self.req = req
        self.symbol = req.symbol
        self.side = req.position_side
        self.client_id = uuid4().hex
        self.payload: Row = {}

    @abstractmethod
    async def authorize(self) -> None: ...

    @abstractmethod
    async def position(self) -> Decimal: ...

    @abstractmethod
    async def send(self) -> Ack: ...

    async def run(self, venue: Derivative) -> int:
        req = self.req
        prefix = venue_prefix(venue.name, venue.product)
        warning = 'Closes the entire selected position as it exists at execution. Check remaining orders, protection and fills separately. Never automatically retry.'
        if req.one_way:
            warning += ' A net position can change direction before execution.'
        plan: Row = {
            'venue': venue.name,
            'action': req.operation,
            'instId': self.symbol,
            'positionMode': req.position_mode,
            'positionSide': self.side,
            'marginMode': req.margin_mode,
            'order': self.payload,
            'effect': 'close',
            'scope': 'full_position',
            'warning': warning + self.warning,
            'lookup': f'{prefix} account get-positions --symbol {self.symbol}',
            'productChecked': req.submit or req.check,
        }
        if req.check or req.submit:
            spec = await venue.market.get_instrument(self.symbol)
        if not req.submit:
            emit(**plan, status='preview')
            return 0
        require_terminal()
        await self.authorize()
        before = await self.position()
        if not before:
            emit(**plan, status='unchanged', positionFlat=True)
            return 0
        if venue.capabilities.close_position_method == 'zero-quantity' and (
            not spec.market_max or before > spec.market_max
        ):
            raise UnsupportedError(
                'Position exceeds single native full close limit', capability='close_position_limit'
            )
        require_terminal()
        if spec.expires_at is not None:
            active(spec.expires_at)
        emit(**plan, status='preview', observedQuantity=format(before, 'f'))
        remaining = None
        ack = Ack()
        try:
            ack = await self.send()
            if ack.status == 'accepted':
                remaining = await self.position()
                if remaining:
                    ack = Ack('unknown', ack.order_id, ack.code)
        except (
            TypeError,
            ValueError,
            RejectedError,
            OSError,
            IndexError,
            KeyError,
            ArithmeticError,
            KeyboardInterrupt,
            EOFError,
            asyncio.CancelledError,
        ):
            ack = Ack('unknown', ack.order_id, ack.code)
        if ack.order_id or (self.client_id and venue.capabilities.order_client_lookup):
            flag = '--order-id' if ack.order_id else '--client-id'
            plan['orderLookup'] = (
                f'{prefix} trade get-order --symbol {self.symbol} {flag} {ack.order_id or self.client_id}'
            )
        elif self.client_id:
            plan['orderLookup'] = f'{prefix} trade get-open-orders --symbol {self.symbol}'
            plan['fillsLookup'] = f'{prefix} trade get-fills --symbol {self.symbol}'
        emit(
            **plan,
            status=ack.status,
            ordId=ack.order_id,
            clOrdId=self.client_id,
            code=ack.code,
            positionFlat=not remaining if remaining is not None else None,
            remainingQuantity=format(remaining, 'f') if remaining is not None else None,
        )
        return receipt_exit(ack.status)
