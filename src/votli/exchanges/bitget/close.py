from decimal import Decimal
from typing import TYPE_CHECKING

from votli.core.rest import Call, one, row, rows, text
from votli.core.values import number
from votli.exchanges.bitget import read
from votli.exchanges.bitget.client import ORIGIN, PREFIX, Client, currency, product_type
from votli.exchanges.bitget.trade import reject
from votli.products.derivatives.close import Close
from votli.products.receipts import Ack, order_id


if TYPE_CHECKING:
    from votli.products.derivatives import models as dm


class NativeClose(Close):
    def __init__(self, req: dm.ClosePosition):
        super().__init__(req)
        self.client_id = None
        self.mode = 'one_way_mode' if req.one_way else 'hedge_mode'
        self.margin = 'crossed' if req.margin_mode == 'cross' else 'isolated'
        self.payload = {'symbol': self.symbol, 'productType': product_type(self.symbol)}
        if not req.one_way:
            self.payload['holdSide'] = self.side

    async def authorize(self) -> None:
        self.api = Client(currency(self.symbol))
        if (await read.permissions(self.api))['canTrade'] is not True:
            raise ValueError('Missing Bitget order permission')
        config = await read.config(self.api, self.symbol)
        if config.get('posMode') != self.mode or config.get('marginMode') != self.margin:
            raise ValueError('Bitget settings mismatch')

    async def position(self) -> Decimal:
        items = await read.positions(self.api, self.symbol)
        for item in items:
            if (
                item.get('posMode') != self.mode
                or item.get('holdSide') not in ('long', 'short')
                or item.get('marginMode') != self.margin
            ):
                raise ValueError('Unexpected Bitget position')
            if self.req.one_way and number(item.get('total')) and item['holdSide'] != self.side:
                raise ValueError('Opposite net position')
        found = [i for i in items if i['holdSide'] == self.side]
        return number(one(found).get('total')) if found else Decimal(0)

    async def send(self) -> Ack:
        status, raw = await Call(
            PREFIX + 'order/close-positions', method='POST', payload=self.payload
        ).send(ORIGIN, self.api.sign)
        data = row(raw)
        if status != 200 or data.get('code') != '00000':
            return reject(data.get('code')) if status < 500 else Ack()
        result = row(data.get('data'))
        ok = rows(result.get('successList'))
        failed = rows(result.get('failureList'))
        if any(i.get('symbol') != self.symbol for i in ok + failed):
            return Ack()
        if failed:
            return Ack('partial' if ok else 'rejected')
        return Ack('accepted', order_id(text(one(ok).get('orderId'))), '00000')
