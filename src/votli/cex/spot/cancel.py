"""One symbol, one native request and a fresh snapshot. No per-order fallback."""

from typing import TYPE_CHECKING

from votli.cex.cancel import CancelAll
from votli.cex.rest import rows, text
from votli.cex.spot import models as s
from votli.cex.spot import records


if TYPE_CHECKING:
    from collections.abc import Callable

    from votli import models as m
    from votli.cex.spot.base import Spot


class CashCancel(CancelAll):
    def __init__(self, venue: Spot, req: m.CancelAllOrders):
        super().__init__(req)
        self.venue = venue
        self.req = req
        self.observed: set[str] = set()

    async def pending(self) -> tuple[list[str], bool]:
        limit = 50
        entries = await self.venue.orders(s.GetOpenOrders(symbol=self.symbol, limit=limit))
        if len(entries) > limit or any(
            item.get('instId') != self.symbol
            or item.get('state') not in ('live', 'partially_filled', 'pending')
            for item in entries
        ):
            raise ValueError('Unexpected cash cancellation scope')
        ids = [self.venue.validate_id(text(item.get('ordId'))) for item in entries]
        self.observed = set(ids)
        return ids, len(ids) == limit

    async def send(self) -> str:
        return await self.venue.cancel_pair(self.req, self.observed)


def canceled_orders(
    data: object,
    symbol: str,
    observed: set[str],
    validate: Callable[[str], str],
) -> str:
    """Spot openOrders responses can include order lists and individual cancellations."""
    matched: set[str] = set()
    for item in records.scoped(rows(data), symbol):
        if 'orderReports' in item:
            group = records.scoped(rows(item['orderReports']), symbol)
            members = records.scoped(rows(item.get('orders')), symbol)
            if (
                item.get('listStatusType') != 'ALL_DONE'
                or item.get('listOrderStatus') != 'ALL_DONE'
                or not group
                or len(members) != len(group)
                or {records.reference(r, 'orderId') for r in group}
                != {records.reference(r, 'orderId') for r in members}
            ):
                return 'unknown'
        else:
            group = [item]
        for report in group:
            oid = validate(records.reference(report, 'orderId'))
            if oid in matched or report.get('status') not in ('CANCELED', 'PARTIALLY_CANCELED'):
                return 'unknown'
            matched.add(oid)
    return 'accepted' if observed and observed <= matched else 'unknown'
