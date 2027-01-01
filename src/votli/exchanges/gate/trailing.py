"""Native Gate AutoOrder trailing stops. The price-order API has separate IDs."""

from typing import TYPE_CHECKING

from votli.core.rest import Call, row
from votli.core.values import positive
from votli.exchanges.gate.client import ORIGIN
from votli.exchanges.gate.read import order_id, trail_data
from votli.exchanges.gate.trade import GateOrders, reject
from votli.products.derivatives.orders import amount
from votli.products.derivatives.trailing import Trailing
from votli.products.receipts import Ack


if TYPE_CHECKING:
    from votli.products.derivatives import models as dm


class NativeTrailing(Trailing):
    lookup_suffix = ' --trailing'

    def __init__(self, req: dm.PlaceTrailingStop):
        super().__init__(req)
        self.orders = GateOrders(req.close())
        self.client_id = None
        selling = req.position_side == 'long'
        self.payload = {
            'contract': req.symbol,
            'amount': ('-' if selling else '') + amount(req.quantity),
            'price_offset': amount(req.callback_pct) + '%'
            if req.callback_pct is not None
            else amount(req.callback_distance),
            'activation_price': amount(req.activation_price)
            if req.activation_price is not None
            else '0',
            'price_type': {'last': 1, 'index': 2, 'mark': 3}[req.trigger_type],
            'is_gte': selling,
            'reduce_only': True,
            'position_related': True,
            'position_mode': 'single' if req.one_way else 'dual',
            'pos_margin_mode': req.margin_mode,
            'text': self.orders.items[0].client_id,
        }

    async def check(self) -> str:
        terms = await self.orders.check()
        tick = row(terms['ticker'])
        basis = {'last': 'lastPrice', 'mark': 'markPrice', 'index': 'index_price'}[
            self.req.trigger_type
        ]
        return self.validate_prices(positive(row(terms['instrument'])['price_tick']), tick[basis])

    async def prepare(self) -> None:
        await self.orders.prepare()

    async def send(self) -> Ack:
        status, raw = await Call(
            self.orders.api.prefix + 'autoorder/v1/trail/create',
            method='POST',
            payload=self.payload,
        ).send(ORIGIN, self.orders.api.sign)
        if 400 <= status < 500:
            return reject(row(raw).get('label'))
        return Ack('accepted', order_id(trail_data(raw))) if status == 201 else Ack()
