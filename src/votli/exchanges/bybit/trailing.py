"""V5 position/trading-stop follows the full position and returns no order ID."""

from typing import TYPE_CHECKING

from votli.core.events import emit, receipt_exit
from votli.core.rest import Call, one, row
from votli.core.values import Row, number, positive
from votli.exchanges.bybit import market, read
from votli.exchanges.bybit.client import ORIGIN, Client, category
from votli.exchanges.bybit.trade import rejected
from votli.products.derivatives.orders import amount
from votli.products.derivatives.trailing import Trailing
from votli.products.receipts import Ack, venue_prefix


if TYPE_CHECKING:
    from votli.products.derivatives import models as dm


class NativeTrailing(Trailing):
    api: Client

    def __init__(self, req: dm.PlaceTrailingStop):
        super().__init__(req)
        self.client_id = None
        self.index = 0 if req.one_way else 1 if req.position_side == 'long' else 2
        self.payload = {
            'category': category(req.symbol),
            'symbol': req.symbol,
            'positionIdx': self.index,
            'tpslMode': 'Full',
            'trailingStop': amount(req.callback_distance),
        }
        if req.activation_price is not None:
            self.payload['activePrice'] = amount(req.activation_price)

    async def check(self) -> str:
        spec = await self.instrument()
        tick = await market.ticker(self.symbol)
        return self.validate_prices(spec.price_tick, tick['lastPrice'])

    async def prepare(self) -> None:
        self.api = Client()
        if (await read.permissions(self.api))['canTrade'] is not True:
            raise ValueError('Bybit order permission unavailable')
        config = await self.api.get('account/info')
        expected = 'ISOLATED_MARGIN' if self.req.margin_mode == 'isolated' else 'REGULAR_MARGIN'
        if config.get('marginMode') != expected:
            raise ValueError('Margin mode mismatch')
        positions = await read.positions(self.api, self.symbol)
        target = one(
            [
                i
                for i in positions
                if type(i.get('positionIdx')) is int and i['positionIdx'] == self.index
            ]
        )
        if target.get('positionStatus') != 'Normal' or target.get('side') != (
            'Buy' if self.req.position_side == 'long' else 'Sell'
        ):
            raise ValueError('Unexpected position')
        positive(target.get('size'))
        if number(target.get('trailingStop')):
            raise ValueError('Position has an existing trailing stop')

    async def send(self) -> Ack:
        status, raw = await Call(
            '/v5/position/trading-stop', method='POST', payload=self.payload
        ).send(ORIGIN, self.api.sign)
        data = row(raw)
        code = data.get('retCode')
        if status >= 500 or type(code) is not int:
            return Ack()
        if code != 0:
            return rejected(code)
        return Ack('accepted', code='0') if status == 200 and data.get('result') == {} else Ack()

    def report(self, venue: str, ack: Ack) -> int:
        info: Row = {
            'venue': venue,
            'action': self.req.operation,
            'instId': self.symbol,
            'status': ack.status,
            'positionIdx': self.index,
            'protectionVerified': False,
            'lookup': f'{venue_prefix(venue, self.exchange.product)} account get-positions --symbol {self.symbol}',
            'warning': 'Verify trailingStop on the intended position before any further action. Never replay the request.',
        }
        if ack.code:
            info['code'] = ack.code
        emit(**info)
        return receipt_exit(ack.status)
