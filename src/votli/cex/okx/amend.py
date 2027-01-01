"""Use OKX order-specific amendment checks before one native batch write."""

from typing import TYPE_CHECKING

from votli import models as m
from votli.cex.expiry import active
from votli.cex.okx import client as api
from votli.cex.okx import plans, queries
from votli.cex.orders import Ack, Orders
from votli.cex.runtime import emit


if TYPE_CHECKING:
    from votli.cex.common import Row


class NativeAmend(Orders[m.AmendBatchOrders]):
    venue = 'okx'
    terms: Row
    auth: api.Auth
    changes: list[Row]

    async def check(self) -> Row:
        from votli.cex.okx.adapter import product

        self.terms = await product(self.symbol, 'amend')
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
        from votli.cex.okx.adapter import credentials, product, verify_mode

        self.auth = credentials('OKX')
        await verify_mode(self.req.changes()[0], self.auth)
        current = await self.snapshot()
        emit(
            current=current,
            change=self.changes,
            warning='New totals include fills. Existing protection is preserved.',
        )
        if current != await self.snapshot() or self.terms != await product(self.symbol, 'amend'):
            raise ValueError('Order or instrument changed during preflight')

    async def send(self) -> list[Ack]:
        result = await api.post(api.AMEND_BATCH, self.auth, self.changes, receipt={})
        return [
            Ack(str(i['status']), str(i['ordId']), str(i.get('sCode', i.get('code', ''))))
            for i in api.results(self.changes, result)
        ]
