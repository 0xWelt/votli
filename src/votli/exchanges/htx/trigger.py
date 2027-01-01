"""Native HTX V5 strategy submissions. Never submit the child directly."""

from typing import TYPE_CHECKING

from votli.core.rest import row
from votli.core.values import positive
from votli.exchanges.htx import read
from votli.exchanges.htx.client import Client
from votli.exchanges.htx.trade import HTXOrders, check_position, submit_strategy
from votli.products.derivatives.orders import amount
from votli.products.derivatives.trailing import Trailing
from votli.products.derivatives.trigger import CheckedTrigger


if TYPE_CHECKING:
    from votli.core.values import Row
    from votli.products.derivatives import models as dm
    from votli.products.receipts import Ack


class NativeTrigger(CheckedTrigger[HTXOrders]):
    lookup_suffix = ' --trigger'

    def __init__(self, req: dm.PlaceTriggerOrder):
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


class NativeTrailing(Trailing):
    lookup_suffix = ' --trailing'

    def __init__(self, req: dm.PlaceTrailingStop):
        super().__init__(req)
        self.child = req.close()
        self.orders = HTXOrders(self.child)
        self.client_id = self.orders.items[0].client_id
        self.payload = {
            'contract_code': req.symbol,
            'type': 'trailing_stop',
            'position_side': 'both' if req.one_way else req.position_side,
            'side': self.child.side,
            'margin_mode': req.margin_mode,
            'volume': amount(req.quantity),
            'algo_client_order_id': self.client_id,
            'order_price_type': req.price_match,
            'callback_rate': format(positive(req.callback_pct) / 100, 'f'),
            'reduce_only': req.one_way,
        }
        if req.activation_price:
            self.payload['active_price'] = amount(req.activation_price)

    def preview(self, venue: str) -> Row:
        return super().preview(venue) | {'referencePriceType': 'last', 'orderCeilingChecked': False}

    async def check(self) -> str:
        terms = await self.terms(self.orders)
        # The live tracking basis is controlled by HTX. Last is a local reference only.
        return self.validate_prices(
            positive(row(terms['instrument'])['price_tick']), row(terms['ticker'])['lastPrice']
        )

    async def prepare(self) -> None:
        self.orders.api = Client()
        if await read.active_mode(self.orders.api) != self.req.position_mode:
            raise ValueError('HTX position mode mismatch')
        await check_position(self.orders.api, self.child)

    async def send(self) -> Ack:
        return await submit_strategy(self.orders.api, self.payload)
