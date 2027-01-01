"""Bitget Classic moving_plan is a quantity-scoped native position stop."""

from decimal import Decimal
from typing import TYPE_CHECKING

from votli.core.rest import row
from votli.core.values import positive
from votli.exchanges.bitget.client import currency, product_type
from votli.exchanges.bitget.trade import BitgetOrders
from votli.products.derivatives.orders import amount
from votli.products.derivatives.trailing import Trailing
from votli.products.receipts import Ack


if TYPE_CHECKING:
    from votli.products.derivatives import models as dm


class NativeTrailing(Trailing):
    def __init__(self, req: dm.PlaceTrailingStop):
        super().__init__(req)
        rate = positive(req.callback_pct)
        if not Decimal('0.01') <= rate <= 10 or rate % Decimal('0.01'):
            raise ValueError('Bitget callback range is 0.01 through 10 at 0.01 precision')
        self.orders = BitgetOrders(req.close())
        self.client_id = self.orders.items[0].client_id
        self.payload = {
            'planType': 'moving_plan',
            'symbol': req.symbol,
            'productType': product_type(self.symbol),
            'marginCoin': currency(self.symbol),
            'holdSide': ('buy' if req.position_side == 'long' else 'sell')
            if req.one_way
            else req.position_side,
            'size': amount(req.quantity),
            'triggerPrice': amount(req.activation_price),
            'triggerType': 'mark_price' if req.trigger_type == 'mark' else 'fill_price',
            'rangeRate': format(rate, 'f'),
            'clientOid': self.client_id,
        }
        self.orders.endpoint = 'place-tpsl-order'
        self.orders.data = self.payload

    async def check(self) -> str:
        terms = await self.terms(self.orders)
        instrument = row(terms['instrument'])
        ticker = row(terms['ticker'])
        return self.validate_prices(
            positive(instrument['price_tick']),
            ticker['markPrice' if self.req.trigger_type == 'mark' else 'lastPrice'],
        )

    async def prepare(self) -> None:
        await self.orders.prepare()

    async def send(self) -> Ack:
        receipts = await self.orders.send()
        return receipts[0] if len(receipts) == 1 else Ack()
