"""Native gate account configuration, independent of order submission."""

from typing import TYPE_CHECKING

from votli.cex.gate import read
from votli.cex.gate.client import ORIGIN, PREFIX, Client
from votli.cex.orders import Ack
from votli.cex.rest import Call, row, rows
from votli.cex.settings import Settings, leverage, margin, mode, state


if TYPE_CHECKING:
    from votli import models as m
    from votli.cex.common import Row


class NativeSettings(Settings):
    def __init__(self) -> None:
        self.api = Client()

    async def position_mode(self) -> str:
        return mode((await read.account(self.api)).get('position_mode'), 'dual', 'single')

    async def leverage(self, symbol: str, _margin_mode: str) -> Row:
        position = await self.position_mode()
        items = await read.positions(self.api, symbol, one_way=position == 'one-way')
        modes = {i.get('mode') for i in items}
        expected = {'dual_long', 'dual_short'} if position == 'hedge' else {'single'}
        if modes != expected or len(modes) != len(items):
            raise ValueError('Missing Gate position mode')
        active = margin(items[0].get('pos_margin_mode'))
        values = set()
        for item in items:
            isolated = leverage(item.get('leverage'))
            if margin(item.get('pos_margin_mode')) != active or (isolated == '0') != (
                active == 'cross'
            ):
                raise ValueError('Inconsistent Gate margin state')
            values.add(
                leverage(item.get('cross_leverage_limit')) if active == 'cross' else isolated
            )
        if len(values) != 1:
            raise ValueError('Inconsistent Gate leverage')
        value = values.pop()
        return state(position, active, value, value)

    async def set_leverage(self, req: m.SetLeverage, _target: Row) -> Ack:
        # Gate couples leverage and margin mode. Never select a different margin mode here.
        path = (
            PREFIX + ('' if req.one_way else 'dual_comp/') + 'positions/' + req.symbol + '/leverage'
        )
        lev = leverage(req.leverage)
        params: Row = (
            {'leverage': lev}
            if req.margin_mode == 'isolated'
            else {'leverage': '0', 'cross_leverage_limit': lev}
        )
        status, raw = await Call(path, params, method='POST').send(ORIGIN, self.api.sign)
        if status == 200:
            results = rows(raw) if isinstance(raw, list) else [row(raw)]
            if results and all(
                r.get('contract') == req.symbol and not r.get('label') for r in results
            ):
                return Ack('accepted')
        elif status < 500 and row(raw).get('label') in (
            'READ_ONLY',
            'INVALID_PARAM_VALUE',
            'LEVERAGE_TOO_HIGH',
        ):
            return Ack('rejected', code=str(row(raw)['label']))
        return Ack()
