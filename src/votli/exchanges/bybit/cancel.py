from typing import TYPE_CHECKING

from votli.core.errors import UnsupportedError
from votli.core.rest import Call, identifier, row, rows, text
from votli.exchanges.bybit import read
from votli.exchanges.bybit.client import ORIGIN, Client, category
from votli.exchanges.bybit.trade import rejected
from votli.products.cancel import CancelAll


if TYPE_CHECKING:
    from votli.core import models as m
    from votli.core.values import Row


class NativeCancel(CancelAll):
    def __init__(self, req: m.CancelAllOrders):
        super().__init__(req)
        self.api = Client()
        self.initial: set[str] | None = None
        self.payload: Row = {'category': category(req.symbol), 'symbol': self.symbol}
        if self.kind != 'all':
            self.payload['orderFilter'] = 'StopOrder' if self.kind == 'algo' else 'Order'

    async def pending(self) -> tuple[list[str], bool]:
        ids = []
        params = self.payload | {'openOnly': 0, 'limit': 50}
        cursors = set()
        for _ in range(256):
            result = await self.api.get('order/realtime', **params)
            records = read.scoped(result, self.symbol)
            if len(records) > 50:
                raise ValueError('Invalid Bybit cancellation page')
            for order in records:
                if self.payload['category'] == 'option' and (
                    order.get('orderStatus') not in ('New', 'PartiallyFilled')
                    or order.get('category', 'option') != 'option'
                ):
                    raise ValueError('Expected active option orders')
                algo = order.get('stopOrderType') not in ('', 'UNKNOWN', None)
                if self.kind != 'all' and algo != (self.kind == 'algo'):
                    raise ValueError('Unexpected Bybit order class')
                ids.append(identifier(text(order.get('orderId'))))
            cursor = result.get('nextPageCursor')
            if self.payload['category'] != 'option' and (
                len(ids) > 500 or (len(ids) == 500 and cursor)
            ):
                raise UnsupportedError(
                    'Bybit may cancel a random subset above 500 orders',
                    capability='cancel_all_limit',
                )
            if cursor in ('', None):
                if self.initial is None:
                    self.initial = set(ids)
                return ids, False
            if not records:
                raise ValueError('Incomplete Bybit cancel scope')
            params['cursor'] = read.next_cursor(result, cursors)
        raise ValueError('Bybit cancellation pagination exceeded')

    async def send(self) -> str:
        status, raw = await Call('/v5/order/cancel-all', method='POST', payload=self.payload).send(
            ORIGIN, self.api.sign
        )
        reply = row(raw)
        code = reply.get('retCode')
        if status != 200 or type(code) is not int or code != 0:
            return rejected(code).status if status < 500 else 'unknown'
        result = row(reply.get('result'))
        if (
            result.get('success') != '1'
            or result.get('category', self.payload['category']) != self.payload['category']
        ):
            return 'unknown'
        orders = rows(result.get('list'))
        ids = {identifier(text(o.get('orderId'))) for o in orders}
        if len(ids) != len(orders) or any(
            o.get('symbol', self.symbol) != self.symbol
            or o.get('category', self.payload['category']) != self.payload['category']
            for o in orders
        ):
            return 'unknown'
        if self.payload['category'] == 'option' and (
            not self.initial or not self.initial.issubset(ids)
        ):
            return 'unknown'
        return 'accepted'
