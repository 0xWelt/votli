"""Native binance account configuration, independent of order submission."""

from typing import TYPE_CHECKING

from votli.cex.binance import client as api
from votli.cex.orders import Ack
from votli.cex.rest import credential, one
from votli.cex.settings import Settings, leverage, margin, state
from votli.envfile import BinanceAuth


if TYPE_CHECKING:
    from votli import models as m
    from votli.cex.common import Row


class NativeSettings(Settings):
    whole = True

    def __init__(self) -> None:
        self.auth = BinanceAuth(*credential('binance'))

    async def position_mode(self) -> str:
        config = api.row(await api.get(api.CONFIG, self.auth))
        flag = config.get('dualSidePosition')
        if type(flag) is not bool:
            raise ValueError('Unconfirmed Binance mode')
        return 'hedge' if flag else 'one-way'

    async def config(self, symbol: str) -> Row:
        return one(api.rows(await api.get(api.SYMBOL, self.auth, symbol=symbol), symbol))

    async def leverage(self, symbol: str, _margin_mode: str) -> Row:
        position = await self.position_mode()
        info = await self.config(symbol)
        return state(
            position,
            margin(info.get('marginType'), 'CROSSED', 'ISOLATED'),
            info.get('leverage'),
            info.get('leverage'),
        )

    async def set_leverage(self, req: m.SetLeverage, _target: Row) -> Ack:
        value = leverage(req.leverage)
        reply = await api.request(api.SET_LEVERAGE, self.auth, symbol=req.symbol, leverage=value)
        data = api.row(reply.data)
        if (
            reply.status == 200
            and 'code' not in data
            and data.get('symbol') == req.symbol
            and leverage(data.get('leverage')) == value
        ):
            return Ack('accepted')
        if reply.status < 500 and data.get('code') in (-1102, -2015, -4028, -4161):
            return Ack('rejected', code=str(data['code']))
        return Ack()
