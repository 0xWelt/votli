"""Never send an empty MEXC symbol, which selects the entire account."""

from typing import TYPE_CHECKING

from votli.cex.cancel import CancelAll
from votli.cex.mexc import market, read, stops
from votli.cex.mexc.client import Client
from votli.cex.mexc.trade import rejection
from votli.cex.rest import row


if TYPE_CHECKING:
    from votli import models as m


class NativeCancel(CancelAll):
    def __init__(self, req: m.CancelAllOrders):
        super().__init__(req)
        self.path = {'ordinary': 'order/cancel_all', 'tp-sl': 'stoporder/cancel_all'}[self.kind]
        self.api = Client()

    async def pending(self) -> tuple[list[str], bool]:
        if self.kind == 'tp-sl':
            return list(await stops.scan(self.api, self.symbol, pending=True)), False
        orders = await read.pending(self.api, self.symbol)
        return [str(item['orderId']) for item in orders], False

    async def send(self) -> str:
        symbol = market.normalize(self.symbol)
        status, raw = await self.api.contract(self.path, {'symbol': symbol})
        reply = row(raw)
        code = reply.get('code')
        if status != 200 or reply.get('success') is not True or type(code) is not int or code != 0:
            return rejection(reply, status).status
        if reply.get('symbol', symbol) != symbol or reply.get('data') not in (None, []):
            return 'unknown'
        return 'accepted'
