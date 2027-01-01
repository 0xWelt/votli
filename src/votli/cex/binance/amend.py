"""One USD-M PUT, using the effective price and quantity of every limit order."""

import time
from typing import TYPE_CHECKING

from votli import models as m
from votli.cex.binance import client as api
from votli.cex.binance import intent, market, preflight, receipt
from votli.cex.expiry import active
from votli.cex.orders import Ack, Orders


if TYPE_CHECKING:
    from votli.cex.common import Row
    from votli.envfile import BinanceAuth


class NativeAmend(Orders[m.AmendBatchOrders]):
    venue = 'binance'
    terms: Row
    auth: BinanceAuth
    changes: list[Row]

    async def check(self) -> Row:
        self.changes = [intent.amendment(change) for change in self.req.changes()]
        self.terms = await market.check(self.symbol, 'amend', self.changes)
        if self.product == 'usdt_futures':
            self.expires_at = active(self.terms.get('deliveryDate'))
        return self.terms

    async def prepare(self) -> None:
        from votli.cex.binance.adapter import credentials

        start = time.monotonic()
        self.auth = credentials('Binance')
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
