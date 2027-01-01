"""Native OKX move_order_stop. No polling or child order placement."""

import time
from typing import TYPE_CHECKING

from votli.core.values import positive
from votli.exchanges.okx import algos, queries
from votli.exchanges.okx import client as api
from votli.exchanges.okx.order import check_size, instrument_type, product_terms
from votli.products.derivatives.orders import amount
from votli.products.derivatives.trailing import Trailing
from votli.products.market.expiry import active
from votli.products.receipts import Ack


if TYPE_CHECKING:
    from votli.products.derivatives import models as dm


class NativeTrailing(Trailing):
    auth: api.Auth

    def __init__(self, req: dm.PlaceTrailingStop):
        super().__init__(req)
        self.child = req.close()
        self.payload = {
            'instId': self.symbol,
            'tdMode': req.margin_mode,
            'side': self.child.side,
            'posSide': 'net' if req.one_way else req.position_side,
            'ordType': 'move_order_stop',
            'sz': amount(req.quantity),
            'algoClOrdId': self.client_id,
        }
        if req.one_way:
            self.payload['reduceOnly'] = True
        if req.activation_price is not None:
            self.payload['activePx'] = amount(req.activation_price)
        if req.callback_pct is not None:
            self.payload['callbackRatio'] = amount(format(positive(req.callback_pct) / 100, 'f'))
        else:
            self.payload['callbackSpread'] = amount(req.callback_distance)

    async def check(self) -> str:
        product = api.one(
            await api.get(
                api.INSTRUMENTS, instType=instrument_type(self.symbol), instId=self.symbol
            )
        )
        terms = product_terms(self.symbol, product, action='close')
        if instrument_type(self.symbol) == 'FUTURES':
            self.expires_at = active(terms.get('expTime'))
        check_size(self.req.quantity, terms, market=True, protected=True)
        quote = api.one(await queries.scoped(api.TICKER, self.symbol))
        if abs(time.time_ns() // 1_000_000 - positive(quote.get('ts'))) > 10000:
            raise ValueError('Stale trailing price')
        return self.validate_prices(positive(terms.get('tickSz')), quote.get('last'))

    async def prepare(self) -> None:
        self.auth = api.credentials('OKX')
        await queries.verify_mode(self.child, self.auth)
        await algos.check_capacity(self.req, self.auth, self.payload, None)

    async def send(self) -> Ack:
        response = await api.post(api.ALGO, self.auth, [self.payload], receipt={})
        item = algos.outcome(self.payload, response)
        return Ack(
            str(item['status']),
            str(item['algoId']) if 'algoId' in item else None,
            str(item['sCode']),
        )
