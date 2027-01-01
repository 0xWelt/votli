"""Native okx account configuration, independent of order submission."""

import json
from typing import TYPE_CHECKING

from votli.core.errors import UnsupportedError
from votli.core.rest import one, rows
from votli.core.values import positive
from votli.exchanges.okx import client as api
from votli.exchanges.okx import queries
from votli.exchanges.okx.order import instrument_type
from votli.products.derivatives.positions import net_size
from votli.products.derivatives.settings import (
    Settings,
    isolated_state,
    leverage,
    margin,
    mode,
    order_margin,
    state,
)
from votli.products.receipts import Ack


if TYPE_CHECKING:
    from votli.core.values import Row
    from votli.products.derivatives import models as dm


async def inverse_config(auth: api.Auth, margin_mode: str, capability: str) -> tuple[str, str]:
    config = api.one(await api.get(api.CONFIG, auth))
    level = config.get('acctLv')
    position = mode(config.get('posMode'), 'long_short_mode', 'net_mode')
    if (
        not isinstance(level, str)
        or level not in ('2', '3', '4')
        or (level == '4' and (position != 'one-way' or margin_mode == 'cross'))
    ):
        raise UnsupportedError('Inapplicable OKX account or margin mode', capability=capability)
    return position, level


def leverage_state(items: list[Row], symbol: str, margin_mode: str, position: str) -> Row:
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


class NativeSettings(Settings):
    scope = 'instrument_or_underlying'

    def __init__(self) -> None:
        self.auth = api.credentials()

    async def collateral(self, req: dm.AdjustIsolatedMargin) -> Row:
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

    async def adjust(self, req: dm.AdjustIsolatedMargin) -> Ack:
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
        return leverage_state(items, symbol, margin_mode, position)

    async def set_leverage(self, req: dm.SetLeverage, _target: Row) -> Ack:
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
        from votli.exchanges.okx.queries import scoped

        existing = await scoped(api.POSITIONS, symbol, self.auth)
        return order_margin({margin(i.get('mgnMode')) for i in existing})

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


class InverseSettings(NativeSettings):
    async def leverage(self, symbol: str, margin_mode: str) -> Row:
        await queries.product(symbol, 'close')
        position, level = await inverse_config(self.auth, margin_mode, 'get_leverage')
        items = await api.get(api.LEVERAGE, self.auth, instId=symbol, mgnMode=margin_mode)
        settle = symbol.partition('-')[0]
        kind = instrument_type(symbol)
        sides = ('long', 'short') if position == 'hedge' else ('net',)
        for item in items:
            if (
                item.get('ccy', '') not in ('', settle)
                or item.get('instType', kind) != kind
                or item.get('posSide') not in sides
            ):
                raise ValueError('Wrong inverse leverage scope')
            positive(item.get('lever'))
        scope = 'contract'
        if margin_mode == 'cross' and kind == 'FUTURES':
            scope = 'underlying'
        elif margin_mode == 'isolated' and position == 'hedge':
            scope = 'contract_side'
        return leverage_state(items, symbol, margin_mode, position) | {
            'leverageScope': scope,
            'settle': settle,
            'accountLevel': level,
            'leverageSource': 'leverage-info',
        }
