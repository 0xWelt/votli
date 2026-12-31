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
    position_product = 'futures/usdt'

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
        # Use the mode-specific endpoint. The older leverage=0 API may switch modes.
        path = PREFIX + 'positions/' + req.symbol + '/set_leverage'
        params: Row = {'leverage': leverage(req.leverage), 'margin_mode': req.margin_mode}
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

    async def margin_info(self, symbol: str) -> Row:
        position = await self.position_mode()
        items = await read.positions(self.api, symbol, one_way=position == 'one-way')
        expected = {'dual_long', 'dual_short'} if position == 'hedge' else {'single'}
        values = {margin(i.get('pos_margin_mode')) for i in items}
        if (
            len(values) != 1
            or len(items) != len(expected)
            or {i.get('mode') for i in items} != expected
        ):
            raise ValueError('Inconsistent Gate margin configuration')
        return {'marginMode': values.pop(), 'positionMode': position}

    async def set_margin(self, symbol: str, desired: Row) -> Ack:
        path = (
            PREFIX
            + ('dual_comp/' if desired['positionMode'] == 'hedge' else '')
            + 'positions/cross_mode'
        )
        params = {'contract': symbol, 'mode': str(desired['marginMode']).upper()}
        status, raw = await Call(path, method='POST', payload=params).send(ORIGIN, self.api.sign)
        if status == 200:
            items = rows(raw) if isinstance(raw, list) else [row(raw)]
            if items and all(i.get('contract') == symbol and not i.get('label') for i in items):
                return Ack('accepted')
        elif status < 500 and row(raw).get('label') in ('READ_ONLY', 'INVALID_PARAM_VALUE'):
            return Ack('rejected', code=str(row(raw)['label']))
        return Ack()

    async def position_info(self, _symbol: str) -> Row:
        return {'positionMode': await self.position_mode()}

    async def set_position(self, _symbol: str, desired: Row) -> Ack:
        value = 'dual' if desired['positionMode'] == 'hedge' else 'single'
        status, raw = await Call(
            PREFIX + 'set_position_mode', {'position_mode': value}, method='POST'
        ).send(ORIGIN, self.api.sign)
        data = row(raw)
        if status == 200 and data.get('position_mode') == value and data.get('currency') == 'USDT':
            return Ack('accepted')
        if status < 500 and data.get('label') in ('READ_ONLY', 'INVALID_PARAM_VALUE'):
            return Ack('rejected', code=str(data['label']))
        return Ack()
