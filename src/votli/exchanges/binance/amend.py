"""One USD-M PUT, using the effective price and quantity of every limit order."""

import time
from typing import TYPE_CHECKING

from votli.exchanges.binance import client as api
from votli.exchanges.binance import intent, market, preflight, receipt
from votli.products.derivatives import models as dm
from votli.products.derivatives.orders import Orders
from votli.products.market.expiry import active
from votli.products.receipts import Ack


if TYPE_CHECKING:
    from votli.core.values import Row
    from votli.exchanges.binance.client import BinanceAuth


class NativeAmend(Orders[dm.AmendBatchOrders]):
    venue = 'binance'
    terms: Row
    auth: BinanceAuth
    changes: list[Row]

    def add_warning(self, result: Row) -> None:
        super().add_warning(result)
        result['warning'] = (
            f'{result["warning"]} Binance resets self-trade prevention on amendment.'
        )

    async def check(self) -> Row:
        self.changes = [intent.amendment(change) for change in self.req.changes()]
        self.terms = await market.check(self.symbol, 'amend', self.changes)
        if self.product == 'usdt_futures':
            self.expires_at = active(self.terms.get('deliveryDate'))
        return self.terms

    async def prepare(self) -> None:
        start = time.monotonic()
        self.auth = api.credentials('Binance')
        await preflight.verify_mode(self.auth, self.symbol, None, one_way=self.req.one_way)
        self.changes = await preflight.changing(
            self.auth, self.symbol, 'amend', self.changes, net=self.req.one_way
        )
        if self.req.one_way:
            for i in self.changes:
                await preflight.check_net_entry(self.auth, self.symbol, i)
        fresh = await market.check(self.symbol, 'amend', self.changes)
        if preflight.stable(fresh) != preflight.stable(self.terms) or time.monotonic() - start > 10:
            raise ValueError('Stale batch amendment preflight')

    async def send(self) -> list[Ack]:
        payload = [
            {
                'symbol': self.symbol,
                'orderId': int(str(i['ordId'])),
                'price': i['newPx'],
                'quantity': i['newSz'],
                'side': str(i['side']).upper(),
            }
            for i in self.changes
        ]
        reply = await api.request(api.AMEND_BATCH, self.auth, batch_orders=payload)
        results, _ = receipt.classify('amend', self.changes, reply)
        return [
            Ack(str(i['status']), str(i['ordId']), str(i['code']) if 'code' in i else None)
            for i in results
        ]
