"""Submit exactly one native conditional order. Never place its child directly."""

import asyncio
from abc import ABC, abstractmethod
from typing import TYPE_CHECKING, Any
from uuid import uuid4

from votli.auth.terminal import require_terminal
from votli.core.errors import RejectedError
from votli.core.events import emit, receipt_exit
from votli.core.rest import row
from votli.core.values import Row, positive
from votli.products.derivatives import models as dm
from votli.products.derivatives.orders import Orders, amount
from votli.products.market.expiry import active
from votli.products.receipts import Ack, trade_prefix


if TYPE_CHECKING:
    from votli.products.derivatives.base import Derivative


class Conditional[T: dm.PositionedWrite](ABC):
    payload: Row
    client_id: str | None
    lookup_suffix: str = ''
    exchange: type[Derivative]
    expires_at: int | None = None

    def __init__(self, req: T):
        self.req = req
        self.symbol = req.symbol
        self.client_id = uuid4().hex

    @abstractmethod
    def preview(self, venue: str) -> Row: ...

    @abstractmethod
    async def check(self) -> str: ...

    @abstractmethod
    async def prepare(self) -> None: ...

    @abstractmethod
    async def send(self) -> Ack: ...

    def report(self, venue: str, ack: Ack) -> int:
        info: Row = {
            'venue': venue,
            'action': self.req.operation,
            'instId': self.symbol,
            'status': ack.status,
            'warning': 'Verify trigger status and any resulting order before further action. Never automatically retry.',
        }
        lookup = trade_prefix(venue, self.exchange.product) + ' '
        if self.client_id:
            info['algoClOrdId'] = self.client_id
        if ack.code:
            info['code'] = ack.code
        if ack.order_id:
            info['algoId'] = ack.order_id
            lookup += f'get-algo-order --symbol {self.symbol} --algo-id {ack.order_id}'
        elif self.client_id:
            lookup += f'get-algo-order --symbol {self.symbol} --algo-client-id {self.client_id}'
        else:
            lookup += f'get-open-algo-orders --symbol {self.symbol}'
        info['lookup'] = lookup + self.lookup_suffix
        emit(**info)
        return receipt_exit(ack.status)

    async def instrument(self) -> dm.Instrument:
        spec = await self.exchange._instrument(self.symbol)
        self.expires_at = spec.expires_at
        return spec

    async def terms(self, orders: Orders[Any]) -> Row:
        spec = await self.instrument()
        tick = await type(orders).ticker(self.symbol)
        return orders.check_terms(spec, tick)

    async def run(self, exchange: type[Derivative]) -> int:
        self.exchange = exchange
        venue = exchange.name
        req = self.req
        plan = self.preview(venue)
        if req.submit:
            require_terminal()
        if req.submit or req.check:
            plan['referencePrice'] = await self.check()
        emit(**plan)
        if not req.submit:
            return 0
        try:
            await self.prepare()
            # Recheck price and specifications immediately before the single write.
            await self.check()
            require_terminal()
            if self.expires_at is not None:
                active(self.expires_at)
        except (
            ValueError,
            RejectedError,
            OSError,
            KeyboardInterrupt,
            EOFError,
            asyncio.CancelledError,
        ):
            emit(venue=venue, action=req.operation, instId=self.symbol, status='not_sent')
            raise
        try:
            ack = await self.send()
        except asyncio.CancelledError:
            self.report(venue, Ack())
            raise
        except (
            ValueError,
            RejectedError,
            TypeError,
            KeyError,
            IndexError,
            ArithmeticError,
            OSError,
            KeyboardInterrupt,
            EOFError,
        ):
            ack = Ack()
        return self.report(venue, ack)


class Trigger(Conditional[dm.PlaceTriggerOrder]):
    inferred_direction = False

    def __init__(self, req: dm.PlaceTriggerOrder):
        super().__init__(req)
        self.child = req.underlying()
        self.trigger = amount(req.trigger_price)
        self.up = req.trigger_direction == 'up'
        self.mark = req.trigger_type == 'mark'

    def check_direction(self, reference: object) -> str:
        current = positive(reference)
        price = positive(self.trigger)
        if price == current or (price > current) != self.up:
            raise ValueError('Trigger level reached or crossed')
        return format(current, 'f')

    def preview(self, venue: str) -> Row:
        req = self.req
        plan: Row = {
            'venue': venue,
            'action': req.operation,
            'instId': self.symbol,
            'status': 'preview',
            'environment': 'live' if req.submit else 'public' if req.check else 'offline',
            'productChecked': req.submit or req.check,
            'order': self.payload,
            'positionSide': req.position_side,
            'marginMode': req.margin_mode,
            'triggerType': req.trigger_type,
            'triggerPrice': self.trigger,
            'triggerDirection': req.trigger_direction,
            'warning': 'An accepted trigger does not guarantee a fill. No linked protection is created.',
        }
        if self.inferred_direction:
            plan['warning'] = (
                'The venue infers direction at acceptance. Price can cross in flight. '
                + str(plan['warning'])
            )
        return plan


class CheckedTrigger[T: Orders[Any]](Trigger):
    orders: T

    async def check(self) -> str:
        terms = await self.terms(self.orders)
        spec = row(terms['instrument'])
        if positive(self.trigger) % positive(spec['price_tick']):
            raise ValueError('Off-grid trigger price')
        if spec.get('stop_max') and positive(self.req.quantity) > positive(spec['stop_max']):
            raise ValueError('Quantity exceeds stop maximum')
        tick = row(terms['ticker'])
        return self.check_direction(tick['markPrice' if self.mark else 'lastPrice'])

    async def prepare(self) -> None:
        await self.orders.prepare()

    async def send(self) -> Ack:
        receipts = await self.orders.send()
        return receipts[0] if len(receipts) == 1 else Ack()
