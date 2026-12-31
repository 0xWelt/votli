"""Native okx account configuration, independent of order submission."""

import json
from typing import TYPE_CHECKING

from votli.cex.common import net_size, positive
from votli.cex.okx import client as api
from votli.cex.okx import queries
from votli.cex.orders import Ack
from votli.cex.rest import credential, one, rows
from votli.cex.settings import Settings, isolated_state, leverage, margin, mode, state


if TYPE_CHECKING:
    from votli import models as m
    from votli.cex.common import Row


class NativeSettings(Settings):
    scope = 'instrument_or_underlying'

    def __init__(self) -> None:
        self.auth = api.Auth(*credential('okx'))

    async def collateral(self, req: m.AdjustIsolatedMargin) -> Row:
        if await self.position_mode() != req.position_mode:
            raise ValueError('OKX position mode mismatch')
        side = 'net' if req.one_way else req.position_side
        positions = await queries.scoped(api.POSITIONS, req.symbol, self.auth)
        item = one(
            [i for i in positions if i.get('mgnMode') == 'isolated' and i.get('posSide') == side]
        )
        if item.get('ccy', 'USDT') not in ('', 'USDT'):
            raise ValueError('Unexpected OKX margin currency')
        size = (
            format(net_size(item.get('pos'), req.position_side), 'f')
            if req.one_way
            else item.get('pos')
        )
        return isolated_state(size, item.get('margin'))

    async def adjust(self, req: m.AdjustIsolatedMargin) -> Ack:
        body = {
            'instId': req.symbol,
            'posSide': 'net' if req.one_way else req.position_side,
            'amt': str(req.amount),
            'type': req.direction,
        }
        result = await api.transport(
            api.ADJUST_MARGIN, self.auth, json.dumps(body, separators=(',', ':')).encode()
        )
        code = api.code(result.get('code'))
        if code != '0':
            return Ack('rejected' if code in ('51000', '50113', '50120') else 'unknown', code=code)
        item = one(rows(result.get('data')))
        if any(item.get(k) != body[k] for k in ('instId', 'posSide', 'type')) or positive(
            item.get('amt')
        ) != positive(req.amount):
            return Ack()
        return Ack('accepted', code=code)

    async def position_mode(self) -> str:
        config = api.one(await api.get(api.CONFIG, self.auth))
        return mode(config.get('posMode'), 'long_short_mode', 'net_mode')

    async def leverage(self, symbol: str, margin_mode: str) -> Row:
        position = await self.position_mode()
        items = await api.get(api.LEVERAGE, self.auth, instId=symbol, mgnMode=margin_mode)
        if not items or any(
            i.get('instId') != symbol or i.get('mgnMode') != margin_mode for i in items
        ):
            raise ValueError('OKX leverage response mismatch')
        by_side = {str(i.get('posSide')): leverage(i.get('lever')) for i in items}
        if len(by_side) != len(items):
            raise ValueError('Repeated OKX leverage side')
        if by_side.keys() == {'long', 'short'} and position == 'hedge':
            return state(position, margin_mode, by_side['long'], by_side['short'])
        if (
            len(items) != 1
            or items[0].get('posSide') not in ('net', '', None)
            or (position == 'hedge' and margin_mode == 'isolated')
        ):
            raise ValueError('Incomplete OKX leverage response')
        return state(position, margin_mode, items[0]['lever'], items[0]['lever'])

    async def set_leverage(self, req: m.SetLeverage, _target: Row) -> Ack:
        params: Row = {
            'instId': req.symbol,
            'mgnMode': req.margin_mode,
            'lever': leverage(req.leverage),
        }
        if req.position_side != 'both':
            params['posSide'] = req.position_side
        result = await api.transport(
            api.SET_LEVERAGE, self.auth, json.dumps(params, separators=(',', ':')).encode()
        )
        code = api.code(result.get('code'))
        if code != '0':
            return Ack('rejected' if code in ('51000', '50113', '50120') else 'unknown', code=code)
        item = one(rows(result.get('data')))
        if (
            any(item.get(k) != v for k, v in params.items() if k != 'lever')
            or leverage(item.get('lever')) != params['lever']
        ):
            return Ack()
        return Ack('accepted', code=code)

    async def margin_info(self, symbol: str) -> Row:
        from votli.cex.okx.queries import scoped

        existing = await scoped(api.POSITIONS, symbol, self.auth)
        active = {margin(i.get('mgnMode')) for i in existing}
        return {'marginMode': None, 'activePositionModes': sorted(active), 'selectedPerOrder': True}

    async def position_info(self, _symbol: str) -> Row:
        return {'positionMode': await self.position_mode()}

    async def set_position(self, _symbol: str, desired: Row) -> Ack:
        native = 'net_mode' if desired['positionMode'] == 'one-way' else 'long_short_mode'
        data = await api.transport(
            api.SET_POSITION_MODE,
            self.auth,
            json.dumps({'posMode': native}, separators=(',', ':')).encode(),
        )
        code = api.code(data.get('code'))
        if code == '0' and one(rows(data.get('data'))).get('posMode') == native:
            return Ack('accepted', code=code)
        return Ack('rejected' if code in ('51000', '50113', '50120') else 'unknown', code=code)
