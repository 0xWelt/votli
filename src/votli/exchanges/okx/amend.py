"""Use OKX order-specific amendment checks before one native batch write."""

from typing import TYPE_CHECKING

from votli.core.events import emit
from votli.exchanges.okx import client as api
from votli.exchanges.okx import plans, queries
from votli.products.derivatives import models as dm
from votli.products.derivatives.orders import Orders
from votli.products.market.expiry import active
from votli.products.receipts import Ack


if TYPE_CHECKING:
    from votli.core.values import Row


class NativeAmend(Orders[dm.AmendBatchOrders]):
    venue = 'okx'
    terms: Row
    auth: api.Auth
    changes: list[Row]

    async def check(self) -> Row:
        self.terms = await queries.product(self.symbol, 'amend')
        if self.product == 'coin_futures':
            self.expires_at = active(self.terms.get('expTime'))
        self.changes = [plans.amendment(change, self.terms) for change in self.req.changes()]
        return self.terms

    async def snapshot(self) -> list[Row]:
        return [
            await queries.amend_snapshot(
                self.symbol, self.auth, i, self.terms, one_way=self.req.one_way
            )
            for i in self.changes
        ]

    async def prepare(self) -> None:
        self.auth = api.credentials('OKX')
        await queries.verify_mode(self.req.changes()[0], self.auth)
        current = await self.snapshot()
        emit(
            current=current,
            change=self.changes,
            warning='New totals include fills. Existing protection is preserved.',
        )
        if current != await self.snapshot() or self.terms != await queries.product(
            self.symbol, 'amend'
        ):
            raise ValueError('Order or instrument changed during preflight')

    async def send(self) -> list[Ack]:
        result = await api.post(api.AMEND_BATCH, self.auth, self.changes, receipt={})
        return [
            Ack(str(i['status']), str(i['ordId']), str(i.get('sCode', i.get('code', ''))))
            for i in api.results(self.changes, result)
        ]
