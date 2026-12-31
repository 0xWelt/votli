"""Native USDT-M settings on the same client for each compare and change."""

from typing import TYPE_CHECKING

from votli.cex.common import number
from votli.cex.htx.client import Client
from votli.cex.htx.read import active_mode, scoped
from votli.cex.htx.trade import reject
from votli.cex.orders import Ack
from votli.cex.rest import decimal_string, one, row
from votli.cex.settings import Settings, margin, order_margin, state


if TYPE_CHECKING:
    from votli.cex.common import Row


class NativeSettings(Settings):
    position_product = 'USDT-M'

    def __init__(self) -> None:
        self.api = Client()

    async def set_position(self, _symbol: str, desired: Row) -> Ack:
        value = 'dual_side' if desired['positionMode'] == 'hedge' else 'single_side'
        status, reply = await self.api.request('/v5/position/mode', {'position_mode': value})
        code = reply.get('code')
        if status != 200 or type(code) is not int or code != 200:
            return Ack() if reply.get('data') else reject(status, code)
        if row(reply.get('data')).get('position_mode') != value:
            return Ack()
        return Ack('accepted', code='200')

    async def position_info(self, _symbol: str) -> Row:
        return {'positionMode': await active_mode(self.api)}

    async def margin_info(self, symbol: str) -> Row:
        items = await scoped(self.api, 'trade/position/opens', symbol)
        return order_margin(
            {margin(i.get('margin_mode')) for i in items if number(decimal_string(i.get('volume')))}
        )

    async def leverage(self, symbol: str, margin_mode: str) -> Row:
        selected = await active_mode(self.api)
        items = await scoped(self.api, 'position/lever', symbol, margin_mode=margin_mode)

        def side(which: str) -> object:
            key = 'both' if selected == 'one-way' else which
            return one(
                [
                    i
                    for i in items
                    if i.get('margin_mode') == margin_mode and i.get('position_side') == key
                ]
            ).get('lever_rate')

        return state(selected, margin_mode, side('long'), side('short'))
