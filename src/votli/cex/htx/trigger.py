"""Native HTX V5 strategy submissions. Never submit the child directly."""

from typing import TYPE_CHECKING

from votli.cex.htx import read
from votli.cex.htx.client import Client
from votli.cex.htx.trade import HTXOrders, check_position, submit_strategy
from votli.cex.orders import amount
from votli.cex.trigger import CheckedTrigger


if TYPE_CHECKING:
    from votli import models as m
    from votli.cex.orders import Ack


class NativeTrigger(CheckedTrigger[HTXOrders]):
    lookup_suffix = ' --trigger'

    def __init__(self, req: m.PlaceTriggerOrder):
        super().__init__(req)
        self.orders = HTXOrders(self.child)
        self.client_id = self.orders.items[0].client_id
        self.payload = {
            'type': 'trigger',
            'algo_client_order_id': self.client_id,
            'contract_code': req.symbol,
            'side': req.side,
            'margin_mode': req.margin_mode,
            'position_side': 'both' if req.one_way else req.position_side,
            'volume': amount(req.quantity),
            'price': amount(req.price),
            'trigger_price': self.trigger,
            'trigger_price_type': req.trigger_type,
        }

    async def prepare(self) -> None:
        self.orders.api = Client()
        if await read.active_mode(self.orders.api) != self.req.position_mode:
            raise ValueError('HTX position mode mismatch')
        if self.req.one_way or self.req.action == 'close':
            await check_position(self.orders.api, self.child)

    async def send(self) -> Ack:
        return await submit_strategy(self.orders.api, self.payload)
