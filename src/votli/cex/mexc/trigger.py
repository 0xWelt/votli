"""Native conditional orders have their own validity and do not accept client IDs."""

from typing import TYPE_CHECKING

from votli.cex.mexc.client import Client
from votli.cex.mexc.settings import active_mode
from votli.cex.mexc.trade import MEXCOrders, order, rejection
from votli.cex.orders import Ack
from votli.cex.rest import row
from votli.cex.runtime import order_id
from votli.cex.trigger import CheckedTrigger


if TYPE_CHECKING:
    from votli import models as m
    from votli.cex.common import Row


CYCLES = {24: 1, 168: 2}


class NativeTrigger(CheckedTrigger[MEXCOrders]):
    lookup_suffix = ' --trigger'

    def __init__(self, req: m.PlaceTriggerOrder):
        super().__init__(req)
        self.client_id = None
        self.orders = MEXCOrders(self.child)
        child = order(self.child, self.orders.items[0])
        self.payload = {
            k: child[k]
            for k in ('symbol', 'side', 'vol', 'openType', 'positionMode', 'reduceOnly')
            if k in child
        }
        if self.child.price:
            self.payload['price'] = child['price']
        self.payload.update(
            orderType=child['type'],
            triggerPrice=self.trigger,
            triggerType=1 if self.up else 2,
            trend=2 if self.mark else 1,
            executeCycle=CYCLES[req.validity_hours or 0],
        )

    def preview(self, venue: str) -> Row:
        return super().preview(venue) | {'validityHours': self.req.validity_hours}

    async def prepare(self) -> None:
        self.orders.api = Client()
        if await active_mode(self.orders.api) != self.req.position_mode:
            raise ValueError('MEXC position mode mismatch')
        terms = await self.orders.placing(self.child)
        if self.req.action == 'open':
            self.payload['leverage'] = terms['leverage']

    async def send(self) -> Ack:
        status, raw = await self.orders.api.contract('planorder/place/v2', self.payload)
        reply = row(raw)
        code = reply.get('code')
        if status != 200 or reply.get('success') is not True or type(code) is not int or code != 0:
            return rejection(reply, status)
        return Ack('accepted', order_id(str(reply.get('data'))), '0')
