from typing import TYPE_CHECKING

from votli.core.rest import Call, decimal_string, one, row
from votli.exchanges.gate import read
from votli.exchanges.gate.client import DELIVERY, ORIGIN, Client, prefix
from votli.exchanges.gate.trade import reject
from votli.products.derivatives.close import Close
from votli.products.derivatives.positions import net_size
from votli.products.receipts import Ack


if TYPE_CHECKING:
    from decimal import Decimal

    from votli.products.derivatives import models as dm


class NativeClose(Close):
    def __init__(self, req: dm.ClosePosition):
        super().__init__(req)
        self.client_id = 't-' + str(self.client_id)[:24]
        self.payload = {
            'contract': self.symbol,
            'size': 0 if prefix(self.symbol) == DELIVERY else '0',
            'price': '0',
            'tif': 'ioc',
            'text': self.client_id,
        }
        if req.one_way:
            self.payload['close'] = True
        else:
            self.payload.update(auto_size='close_' + self.side, reduce_only=True)

    async def authorize(self) -> None:
        self.api = Client(
            inverse=self.symbol == 'BTC_USD', delivery=prefix(self.symbol) == DELIVERY
        )
        account = await read.account(self.api)
        if account.get('position_mode') != (
            'single' if self.req.one_way else 'dual'
        ) or account.get('in_dual_mode', not self.req.one_way) is not (not self.req.one_way):
            raise ValueError('Gate position mode mismatch')

    async def position(self) -> Decimal:
        items = await read.positions(self.api, self.symbol, one_way=self.req.one_way)
        mode = 'single' if self.req.one_way else 'dual_' + self.side
        pos = one([p for p in items if p.get('mode') == mode])
        if pos.get('pos_margin_mode') != self.req.margin_mode:
            raise ValueError('Gate margin mode mismatch')
        return net_size(decimal_string(pos.get('size')), self.side)

    async def send(self) -> Ack:
        status, raw = await Call(
            self.api.prefix + 'orders', method='POST', payload=self.payload
        ).send(ORIGIN, self.api.sign)
        data = row(raw)
        if status not in (200, 201):
            return reject(data.get('label')) if status < 500 else Ack()
        if (
            data.get('label')
            or data.get('text') != self.client_id
            or data.get('contract') != self.symbol
            or data.get('status') not in ('open', 'finished')
        ):
            return Ack()
        if data.get('is_close' if self.req.one_way else 'is_reduce_only') is not True:
            return Ack()
        return Ack('accepted', read.order_id(data))
