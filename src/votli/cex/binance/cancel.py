from typing import TYPE_CHECKING

from votli.cex.binance import client as api
from votli.cex.binance import read, receipt
from votli.cex.cancel import CancelAll


if TYPE_CHECKING:
    from votli import models as m


class NativeCancel(CancelAll):
    inverse = False

    def __init__(self, req: m.CancelAllOrders):
        from votli.cex.binance.adapter import credentials

        super().__init__(req)
        self.auth = credentials('Binance')
        self.algo = self.kind == 'algo'

    async def pending(self) -> tuple[list[str], bool]:
        orders = await read.pending(
            self.auth, self.symbol, strategy=self.algo, inverse=self.inverse
        )
        return [str(order['algoId' if self.algo else 'ordId']) for order in orders], False

    async def send(self) -> str:
        endpoint = (
            (api.CM_CANCEL_ALL_ALGOS if self.algo else api.CM_CANCEL_ALL)
            if self.inverse
            else (api.CANCEL_ALL_ALGOS if self.algo else api.CANCEL_ALL)
        )
        response = await api.request(endpoint, self.auth, symbol=self.symbol)
        data = api.row(response.data)
        if (
            response.status == 200
            and data.get('code') == 200
            and data.get('symbol', self.symbol) == self.symbol
        ):
            return 'accepted'
        return 'rejected' if receipt.rejected(data, response.status) else 'unknown'


class CoinCancel(NativeCancel):
    inverse = True
