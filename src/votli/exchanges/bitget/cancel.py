from typing import TYPE_CHECKING

from votli.core.rest import Call, row, rows, text
from votli.exchanges.bitget import read
from votli.exchanges.bitget.client import ORIGIN, PREFIX, Client, currency, product_type
from votli.exchanges.bitget.trade import reject
from votli.products.cancel import CancelAll
from votli.products.receipts import order_id


if TYPE_CHECKING:
    from votli.core import models as m
    from votli.core.values import Row


class NativeCancel(CancelAll):
    def __init__(self, req: m.CancelAllOrders):
        super().__init__(req)
        self.api = Client(currency(self.symbol))
        self.trigger = self.kind == 'trigger'

    async def pending(self) -> tuple[list[str], bool]:
        records, capped = await read.pending(
            self.api, self.symbol, 100, algo=self.trigger, trigger=self.trigger
        )
        return [order_id(text(r.get('orderId'))) for r in records], capped

    async def send(self) -> str:
        # cancel-all-orders has product scope. These endpoints bind a symbol.
        path = 'cancel-plan-order' if self.trigger else 'batch-cancel-orders'
        payload: Row = {
            'symbol': self.symbol,
            'productType': product_type(self.symbol),
            'marginCoin': currency(self.symbol),
        }
        if self.trigger:
            payload['planType'] = 'normal_plan'
        status, raw = await Call(PREFIX + 'order/' + path, method='POST', payload=payload).send(
            ORIGIN, self.api.sign
        )
        reply = row(raw)
        if status >= 500:
            return 'unknown'
        if status != 200 or reply.get('code') != '00000':
            return reject(reply.get('code')).status
        data = row(reply.get('data'))
        ok = rows(data.get('successList'))
        failed = rows(data.get('failureList'))
        ids = {order_id(text(r.get('orderId'))) for r in ok + failed}
        if len(ids) != len(ok) + len(failed) or any(
            r.get('symbol', self.symbol) != self.symbol for r in ok + failed
        ):
            return 'unknown'
        if failed:
            return 'partial' if ok else 'rejected'
        return 'accepted'
