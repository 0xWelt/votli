from typing import TYPE_CHECKING

from votli.core.rest import Call, row, rows
from votli.exchanges.gate import read
from votli.exchanges.gate.client import DELIVERY, ORIGIN, Client, prefix
from votli.exchanges.gate.trade import reject
from votli.products.cancel import CancelAll


if TYPE_CHECKING:
    from votli.core import models as m


class NativeCancel(CancelAll):
    def __init__(self, req: m.CancelAllOrders, api: Client | None = None):
        super().__init__(req)
        self.initial: set[str] | None = None
        self.api = api or Client(
            inverse=self.symbol == 'BTC_USD', delivery=prefix(self.symbol) == DELIVERY
        )
        self.algo = self.kind == 'algo'
        self.path = 'price_orders' if self.algo else 'orders'

    async def pending(self) -> tuple[list[str], bool]:
        orders = rows(await self.api.get(self.path, contract=self.symbol, status='open', limit=100))
        if any(o.get('status') != 'open' for o in orders):
            raise ValueError('Unexpected Gate order status')
        ids = [read.order_id(read.scoped(o, self.symbol, algo=self.algo)) for o in orders]
        if self.initial is None:
            self.initial = set(ids)
        return ids, len(orders) >= 100

    async def send(self) -> str:
        status, raw = await Call(
            self.api.prefix + self.path, {'contract': self.symbol}, method='DELETE'
        ).send(ORIGIN, self.api.sign)
        if 400 <= status < 500:
            return reject(row(raw).get('label')).status
        if status != 200:
            return 'unknown'
        orders = rows(raw)
        ids = {read.order_id(read.scoped(o, self.symbol, algo=self.algo)) for o in orders}
        if len(ids) != len(orders) or any(
            o.get('status') != 'finished' or o.get('finish_as') != 'cancelled' for o in orders
        ):
            return 'unknown'
        if not self.initial or not self.initial.issubset(ids):
            return 'unknown'
        return 'accepted'
