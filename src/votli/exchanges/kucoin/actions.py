"""Keep untriggered stops, ordinary orders and whole-position exits separate."""

from typing import TYPE_CHECKING

from votli.core.rest import Call, row, text
from votli.exchanges.kucoin import read
from votli.exchanges.kucoin.client import Client, rejection
from votli.exchanges.kucoin.settings import margin, mode
from votli.exchanges.kucoin.trade import position_size
from votli.products.cancel import CancelAll
from votli.products.derivatives.close import Close
from votli.products.receipts import order_id


if TYPE_CHECKING:
    from decimal import Decimal

    from votli.core import models as m
    from votli.products.derivatives import models as dm
    from votli.products.receipts import Ack


class NativeCancel(CancelAll):
    def __init__(self, req: m.CancelAllOrders):
        super().__init__(req)
        self.route = {'ordinary': '/api/v3/orders', 'algo': '/api/v1/stopOrders'}[self.kind]
        self.api = Client()
        self.expected: set[str] = set()

    async def pending(self) -> tuple[list[str], bool]:
        path = '/api/v1/stopOrders' if self.kind == 'algo' else '/api/v1/orders'
        # The per-contract limit fits in one page. Reject an incomplete page.
        reply = await self.api.get(
            path, symbol=self.symbol, status='active', currentPage=1, pageSize=100
        )
        items, total = read.numbered(row(reply), 1, 100, None)
        if len(items) != total:
            raise ValueError('Incomplete KuCoin cancellation scope')
        ids = []
        for item in items:
            if item.get('symbol') != self.symbol or item.get('isActive') is not True:
                raise ValueError('Unexpected active KuCoin order')
            if self.kind == 'algo':
                read.verify_kind(item, strategy=True)
                if item.get('stopTriggered') is not False:
                    raise ValueError('Expected an untriggered stop')
            elif item.get('stop') and item.get('stopTriggered') is not True:
                raise ValueError('Unexpected pending stop')
            ids.append(order_id(text(item.get('id'))))
        self.expected = set(ids)
        return ids, False

    async def send(self) -> str:
        call = Call(self.route, {'symbol': self.symbol}, method='DELETE')
        status, raw = await call.send(self.api.origin, self.api.sign)
        reply = row(raw)
        if status != 200 or reply.get('code') != '200000':
            return 'unknown' if reply.get('data') else rejection(status, reply.get('code')).status
        data = row(reply.get('data'))
        ids = data.get('cancelledOrderIds')
        if data.get('symbol', self.symbol) != self.symbol or not isinstance(ids, list):
            return 'unknown'
        actual = {order_id(text(i)) for i in ids}
        if len(ids) != len(actual) or actual != self.expected:
            return 'unknown'
        return 'accepted'


class NativeClose(Close):
    def __init__(self, req: dm.ClosePosition):
        super().__init__(req)
        self.payload = {
            'symbol': self.symbol,
            'type': 'market',
            'closeOrder': True,
            'clientOid': self.client_id,
            'marginMode': req.margin_mode.upper(),
            'positionSide': 'BOTH' if req.one_way else self.side.upper(),
        }

    async def authorize(self) -> None:
        self.api = Client()
        if (
            await mode(self.api) != self.req.position_mode
            or await margin(self.api, self.symbol) != self.req.margin_mode
        ):
            raise ValueError('KuCoin mode mismatch')

    async def position(self) -> Decimal:
        return position_size(self.req, await read.positions(self.api, self.symbol))

    async def send(self) -> Ack:
        return await self.api.write(
            Call('/api/v1/orders', method='POST', payload=self.payload),
            self.symbol,
            client=self.client_id,
        )
