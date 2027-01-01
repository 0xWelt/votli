from typing import TYPE_CHECKING

from votli.exchanges.bitget.trade import BitgetOrders
from votli.products.derivatives.trigger import CheckedTrigger


if TYPE_CHECKING:
    from votli.products.derivatives import models as dm


class NativeTrigger(CheckedTrigger[BitgetOrders]):
    lookup_suffix = ' --trigger'

    def __init__(self, req: dm.PlaceTriggerOrder):
        super().__init__(req)
        self.orders = BitgetOrders(self.child)
        self.client_id = self.orders.items[0].client_id
        self.orders.endpoint = 'place-plan-order'
        self.payload = self.orders.data
        self.payload.pop('force', None)
        self.payload.update(
            planType='normal_plan',
            triggerPrice=self.trigger,
            triggerType='mark_price' if self.mark else 'fill_price',
        )
        if req.one_way:
            self.payload['reduceOnly'] = 'yes' if req.action == 'close' else 'no'
