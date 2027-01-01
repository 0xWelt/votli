"""Native conditional orders have their own validity and do not accept client IDs."""

from typing import TYPE_CHECKING

from votli.core.rest import row
from votli.core.values import positive
from votli.exchanges.mexc.client import Client, rejection
from votli.exchanges.mexc.settings import active_mode
from votli.exchanges.mexc.trade import MEXCOrders, order
from votli.products.derivatives.orders import amount
from votli.products.derivatives.trailing import Trailing
from votli.products.derivatives.trigger import CheckedTrigger
from votli.products.receipts import Ack, order_id


if TYPE_CHECKING:
    from votli.core.values import Row
    from votli.products.derivatives import models as dm


CYCLES = {24: 1, 168: 2}


class NativeTrigger(CheckedTrigger[MEXCOrders]):
    lookup_suffix = ' --trigger'

    def __init__(self, req: dm.PlaceTriggerOrder):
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
        return await submit(self.orders.api, 'planorder/place/v2', self.payload)


class NativeTrailing(Trailing):
    lookup_suffix = ' --trailing'

    def __init__(self, req: dm.PlaceTrailingStop):
        super().__init__(req)
        self.client_id = None
        self.child = req.close()
        self.orders = MEXCOrders(self.child)
        self.payload = {
            'symbol': self.symbol,
            'side': 4 if req.position_side == 'long' else 2,
            'vol': amount(req.quantity),
            'openType': 1 if req.margin_mode == 'isolated' else 2,
            'positionMode': 2 if req.one_way else 1,
            'backType': 2,
            'backValue': amount(req.callback_distance),
            'trend': {'last': 1, 'mark': 2, 'index': 3}[req.trigger_type],
        }
        if req.one_way:
            self.payload['reduceOnly'] = True
        if req.activation_price:
            self.payload['activePrice'] = amount(req.activation_price)

    async def check(self) -> str:
        terms = await self.terms(self.orders)
        ticker = row(terms['ticker'])
        tick = positive(row(terms['instrument'])['price_tick'])
        return self.validate_prices(tick, ticker[self.req.trigger_type + 'Price'], direction=True)

    async def prepare(self) -> None:
        self.orders.api = Client()
        if await active_mode(self.orders.api) != self.req.position_mode:
            raise ValueError('MEXC position mode mismatch')
        pos = await self.orders.closing_position(self.child)
        leverage = pos.get('leverage')
        if type(leverage) is not int or leverage < 1:
            raise ValueError('Missing current MEXC position leverage')
        self.payload['leverage'] = leverage

    async def send(self) -> Ack:
        return await submit(self.orders.api, 'trackorder/place', self.payload)


async def submit(api: Client, path: str, payload: Row) -> Ack:
    status, raw = await api.contract(path, payload)
    reply = row(raw)
    code = reply.get('code')
    if status != 200 or reply.get('success') is not True or type(code) is not int or code != 0:
        return rejection(reply, status)
    return Ack('accepted', order_id(str(reply.get('data'))), '0')
