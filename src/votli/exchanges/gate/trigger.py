from typing import TYPE_CHECKING

from votli.core.rest import Call, row
from votli.exchanges.gate.client import ORIGIN
from votli.exchanges.gate.read import order_id
from votli.exchanges.gate.trade import GateOrders, reject, trigger_size
from votli.products.derivatives.orders import amount
from votli.products.derivatives.trigger import CheckedTrigger
from votli.products.receipts import Ack


if TYPE_CHECKING:
    from votli.products.derivatives import models as dm


class NativeTrigger(CheckedTrigger[GateOrders]):
    order_class = GateOrders

    def __init__(self, req: dm.PlaceTriggerOrder):
        super().__init__(req)
        self.orders = self.order_class(self.child)
        self.client_id = None
        self.payload = {
            'initial': {
                'contract': self.symbol,
                **trigger_size(
                    self.symbol, ('-' if req.side == 'sell' else '') + amount(req.quantity)
                ),
                'price': amount(req.price) if req.price is not None else '0',
                'tif': 'ioc' if req.order_type == 'market' else 'gtc',
                'reduce_only': req.action == 'close',
            },
            'trigger': {
                'strategy_type': 0,
                'price_type': 1 if self.mark else 0,
                'price': self.trigger,
                'rule': 1 if self.up else 2,
            },
        }

    async def send(self) -> Ack:
        status, raw = await Call(
            self.orders.api.prefix + 'price_orders', method='POST', payload=self.payload
        ).send(ORIGIN, self.orders.api.sign)
        data = row(raw)
        if status == 201 and not data.get('label'):
            return Ack('accepted', order_id(data))
        return reject(data.get('label')) if 400 <= status < 500 else Ack()
