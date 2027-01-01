"""V5 ordinary cancellations and scoped exits. Never use the account-wide position route."""

from decimal import Decimal
from typing import TYPE_CHECKING

from votli.core.rest import decimal_string, one, row, rows
from votli.core.values import number
from votli.exchanges.htx import market, read
from votli.exchanges.htx.client import Client
from votli.exchanges.htx.trade import HTXOrders, receipt, reject
from votli.products.cancel import CancelAll
from votli.products.derivatives.close import Close
from votli.products.receipts import Ack, order_id


if TYPE_CHECKING:
    from votli.core import models as m
    from votli.products.derivatives import models as dm


class NativeCancel(CancelAll):
    def __init__(self, req: m.CancelAllOrders):
        super().__init__(req)
        self.api = Client()
        self.observed: set[str] = set()

    async def pending(self) -> tuple[list[str], bool]:
        # The active endpoint is contract-scoped. The first page suffices to verify emptiness.
        items = await read.scoped(self.api, 'trade/order/opens', self.symbol, limit=100)
        if len(items) > 100:
            raise ValueError('Oversized HTX active order page')
        ids = []
        for item in items:
            state = item.get('state')
            if state not in ('new', 'partially_filled') and not (
                type(state) is int and state in (3, 4)
            ):
                raise ValueError('Unexpected HTX order state')
            ids.append(order_id(decimal_string(item.get('order_id'))))
        self.observed = set(ids)
        return ids, len(ids) == 100

    async def send(self) -> str:
        symbol = (
            market.delivery_symbol(self.symbol)
            if '-USDT-' in self.symbol
            else market.normalize(self.symbol)
        )
        status, reply = await self.api.request(
            '/v5/trade/cancel_all_orders', {'contract_code': symbol}
        )
        code = reply.get('code')
        if status != 200 or type(code) is not int or code != 200:
            return 'unknown' if reply.get('data') else reject(status, code).status
        canceled = set()
        for item in rows(reply.get('data')):
            oid = order_id(decimal_string(item.get('order_id')))
            if (
                oid in canceled
                or item.get('contract_code', symbol) != symbol
                or type(item.get('code')) is not int
                or item['code'] != 200
            ):
                return 'unknown'
            canceled.add(oid)
        if not self.observed.issubset(canceled):
            return 'unknown'
        return 'accepted'


class NativeClose(Close):
    def __init__(self, req: dm.ClosePosition):
        super().__init__(req)
        self.client_id = HTXOrders.new_id()
        self.target = 'both' if req.one_way else self.side
        self.payload = {
            'contract_code': self.symbol,
            'margin_mode': req.margin_mode,
            'position_side': self.target,
            'client_order_id': self.client_id,
        }

    async def authorize(self) -> None:
        self.api = Client()
        if await read.active_mode(self.api) != self.req.position_mode:
            raise ValueError('HTX position mode mismatch')

    async def position(self) -> Decimal:
        items = await read.scoped(self.api, 'trade/position/opens', self.symbol)
        allowed = ('both',) if self.req.one_way else ('long', 'short')
        if any(
            i.get('position_side') not in allowed
            or i.get('margin_mode') not in ('cross', 'isolated')
            for i in items
        ):
            raise ValueError('Ambiguous HTX position scope')
        selected = [
            i
            for i in items
            if i['position_side'] == self.target and i['margin_mode'] == self.req.margin_mode
        ]
        if not selected:
            return Decimal(0)
        item = one(selected)
        size = number(decimal_string(item.get('volume')))
        if size and item.get('direction') != ('buy' if self.side == 'long' else 'sell'):
            raise ValueError('Conflicting HTX position direction')
        return size

    async def send(self) -> Ack:
        status, reply = await self.api.request('/v5/trade/position', self.payload)
        code = reply.get('code')
        if status != 200 or type(code) is not int or code != 200:
            return Ack() if reply.get('data') else reject(status, code)
        return receipt(row(reply.get('data')), self.symbol, self.client_id)
