import json
from decimal import Decimal
from typing import TYPE_CHECKING

from votli.core.rest import one, rows
from votli.core.values import number
from votli.exchanges.okx import client as api
from votli.exchanges.okx import queries
from votli.exchanges.okx.settings import NativeSettings
from votli.products.derivatives.close import Close
from votli.products.derivatives.positions import net_size
from votli.products.receipts import Ack


if TYPE_CHECKING:
    from votli.products.derivatives import models as dm


class NativeClose(Close):
    def __init__(self, req: dm.ClosePosition):
        super().__init__(req)
        self.pos = 'net' if req.one_way else self.side
        self.payload = {
            'instId': self.symbol,
            'posSide': self.pos,
            'mgnMode': req.margin_mode,
            'autoCxl': False,
            'clOrdId': self.client_id,
        }

    async def authorize(self) -> None:
        self.settings = NativeSettings()
        if await self.settings.position_mode() != self.req.position_mode:
            raise ValueError('OKX position mode mismatch')

    async def position(self) -> Decimal:
        entries = await queries.scoped(api.POSITIONS, self.symbol, self.settings.auth)
        if any(
            i.get('posSide') not in (('net',) if self.req.one_way else ('long', 'short'))
            or i.get('mgnMode') not in ('cross', 'isolated')
            for i in entries
        ):
            raise ValueError('Unexpected OKX position mode')
        found = [
            i for i in entries if i['posSide'] == self.pos and i['mgnMode'] == self.req.margin_mode
        ]
        if not found:
            return Decimal(0)
        qty = one(found).get('pos')
        return net_size(qty, self.side) if self.req.one_way else number(qty)

    async def send(self) -> Ack:
        response = await api.transport(
            '/api/v5/trade/close-position',
            self.settings.auth,
            json.dumps(self.payload, separators=(',', ':')).encode(),
        )
        code = api.code(response.get('code'))
        if code != '0':
            return Ack(
                'rejected' if code in ('51000', '50113', '50120', '51023') else 'unknown', code=code
            )
        data = one(rows(response.get('data')))
        if any(data.get(k) != self.payload[k] for k in ('instId', 'posSide', 'clOrdId')):
            return Ack()
        return Ack('accepted', code=code)
