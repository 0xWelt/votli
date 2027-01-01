import time
from typing import TYPE_CHECKING

from votli.core.values import positive
from votli.exchanges.okx import algos, queries
from votli.exchanges.okx import client as api
from votli.exchanges.okx.order import check_size, instrument_type, price, product_terms
from votli.products.derivatives.orders import amount
from votli.products.derivatives.trigger import Trigger
from votli.products.market.expiry import active
from votli.products.receipts import Ack


if TYPE_CHECKING:
    from votli.products.derivatives import models as dm


class NativeTrigger(Trigger):
    auth: api.Auth

    def __init__(self, req: dm.PlaceTriggerOrder):
        super().__init__(req)
        self.payload = {
            'instId': self.symbol,
            'tdMode': req.margin_mode,
            'side': req.side,
            'posSide': 'net' if req.one_way else req.position_side,
            'ordType': 'trigger',
            'sz': amount(req.quantity),
            'triggerPx': self.trigger,
            'triggerPxType': req.trigger_type,
            'orderPx': amount(req.price) if req.price is not None else '-1',
            'algoClOrdId': self.client_id,
        }
        if req.one_way and req.action == 'close':
            self.payload['reduceOnly'] = True

    async def check(self) -> str:
        product = api.one(
            await api.get(
                api.INSTRUMENTS, instType=instrument_type(self.symbol), instId=self.symbol
            )
        )
        spec = product_terms(self.symbol, product, action=self.req.action)
        if instrument_type(self.symbol) == 'FUTURES':
            self.expires_at = active(spec.get('expTime'))
        check_size(self.req.quantity, spec, market=self.req.order_type == 'market')
        if positive(self.req.quantity) > positive(product.get('maxTriggerSz')):
            raise ValueError('Above OKX trigger limit')
        price(self.trigger, spec)
        if self.req.price is not None:
            price(self.req.price, spec)
        if self.mark:
            tick = api.one(
                await queries.scoped(api.MARK, self.symbol, instType=instrument_type(self.symbol))
            )
        else:
            tick = api.one(await queries.scoped(api.TICKER, self.symbol))
        if abs(time.time_ns() // 1_000_000 - positive(tick.get('ts'))) > 10000:
            raise ValueError('Stale trigger price')
        return self.check_direction(tick.get('markPx' if self.mark else 'last'))

    async def prepare(self) -> None:
        self.auth = api.credentials('OKX')
        await queries.verify_mode(self.child, self.auth)
        if self.req.action == 'close':
            await algos.check_capacity(self.req, self.auth, self.payload, None)

    async def send(self) -> Ack:
        response = await api.post(api.ALGO, self.auth, [self.payload], receipt={})
        data = algos.outcome(self.payload, response)
        return Ack(
            str(data['status']),
            str(data['algoId']) if 'algoId' in data else None,
            str(data['sCode']),
        )
