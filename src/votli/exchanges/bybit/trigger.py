from typing import TYPE_CHECKING

from votli.core.rest import Call, row
from votli.exchanges.bybit.trade import BybitOrders, basis
from votli.products.derivatives.trigger import CheckedTrigger


if TYPE_CHECKING:
    from votli.products.derivatives import models as dm


class NativeTrigger(CheckedTrigger[BybitOrders]):
    def __init__(self, req: dm.PlaceTriggerOrder):
        super().__init__(req)
        self.orders = BybitOrders(self.child)
        self.client_id = self.orders.items[0].client_id
        self.payload = row(self.orders.call.payload) | {
            'triggerDirection': 1 if self.up else 2,
            'triggerBy': basis(req.trigger_type),
            'triggerPrice': self.trigger,
        }
        self.orders.call = Call('/v5/order/create', method='POST', payload=self.payload)
