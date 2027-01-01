from typing import TYPE_CHECKING

from votli.core.rest import Call, one, row
from votli.core.values import number
from votli.exchanges.bybit import read
from votli.exchanges.bybit.client import ORIGIN, category
from votli.exchanges.bybit.settings import NativeSettings
from votli.exchanges.bybit.trade import receipt, rejected
from votli.products.derivatives.close import Close
from votli.products.receipts import Ack, OrderRef


if TYPE_CHECKING:
    from decimal import Decimal

    from votli.products.derivatives import models as dm


class NativeClose(Close):
    warning = ' Uses Bybit closeOnTrigger. The venue may reduce or cancel other orders. Verify the market size ceiling.'

    def __init__(self, req: dm.ClosePosition):
        super().__init__(req)
        self.index = 0 if req.one_way else 1 if self.side == 'long' else 2
        self.payload = {
            'category': category(req.symbol),
            'symbol': self.symbol,
            'side': 'Sell' if self.side == 'long' else 'Buy',
            'positionIdx': self.index,
            'qty': '0',
            'orderType': 'Market',
            'reduceOnly': True,
            'closeOnTrigger': True,
            'orderLinkId': self.client_id,
        }

    async def authorize(self) -> None:
        self.settings = NativeSettings()
        if (await read.permissions(self.settings.api))['canTrade'] is not True:
            raise ValueError('Missing Bybit order permission')
        if await self.settings.margin_mode() != self.req.margin_mode:
            raise ValueError('Bybit margin mode mismatch')

    async def position(self) -> Decimal:
        entries = await read.positions(self.settings.api, self.symbol)
        expected = (0,) if self.req.one_way else (1, 2)
        if any(
            type(i.get('positionIdx')) is not int or i.get('positionIdx') not in expected
            for i in entries
        ):
            raise ValueError('Bybit mode mismatch')
        item = one([i for i in entries if i['positionIdx'] == self.index])
        size = number(item.get('size'))
        if size and (
            item.get('side') != ('Buy' if self.side == 'long' else 'Sell')
            or item.get('positionStatus') != 'Normal'
        ):
            raise ValueError('Unexpected Bybit position')
        return size

    async def send(self) -> Ack:
        status, raw = await Call('/v5/order/create', method='POST', payload=self.payload).send(
            ORIGIN, self.settings.api.sign
        )
        data = row(raw)
        code = data.get('retCode')
        if status != 200 or type(code) is not int or code != 0:
            return rejected(code) if status < 500 else Ack()
        return receipt(
            OrderRef(client_id=self.client_id), row(data.get('result')), code, self.symbol
        )
