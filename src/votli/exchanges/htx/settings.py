"""Native USDT-M settings on the same client for each compare and change."""

from typing import TYPE_CHECKING

from votli.core.rest import decimal_string, one, row, text
from votli.core.values import number, positive
from votli.exchanges.htx.client import Client
from votli.exchanges.htx.read import active_mode, scoped
from votli.exchanges.htx.trade import reject
from votli.products.derivatives.settings import (
    Settings,
    isolated_state,
    leverage,
    margin,
    order_margin,
    state,
)
from votli.products.receipts import Ack


if TYPE_CHECKING:
    from votli.core.values import Row
    from votli.products.derivatives import models as dm


def level(value: object) -> str:
    n = positive(decimal_string(value))
    if n % 1:
        raise ValueError('HTX leverage must be whole')
    return leverage(n)


def sides(items: list[Row], selected: str, margin_mode: str) -> dict[str, Row]:
    by_side: dict[str, Row] = {}
    allowed = ('both',) if selected == 'one-way' else ('long', 'short')
    for item in items:
        side = text(item.get('position_side'))
        if item.get('margin_mode') != margin_mode or side not in allowed or side in by_side:
            raise ValueError('HTX leverage scope mismatch')
        by_side[side] = item
    if selected == 'one-way':
        return dict.fromkeys(('long', 'short'), one(items))
    if margin_mode == 'cross':
        # V5 shares the cross setting even when it returns just one row.
        if len({level(i.get('lever_rate')) for i in items}) != 1:
            raise ValueError('Inconsistent cross leverage')
        if len(items) == 1:
            return dict.fromkeys(('long', 'short'), one(items))
    if len(by_side) != 2:
        raise ValueError('Incomplete HTX leverage response')
    return by_side


class NativeSettings(Settings):
    whole = True
    position_product = 'USDT-M'

    def __init__(self) -> None:
        self.api = Client()

    async def change(self, route: str, body: Row) -> tuple[Ack, object]:
        status, reply = await self.api.request('/v5/position/' + route, body)
        code = reply.get('code')
        if status != 200 or type(code) is not int or code != 200:
            return (Ack() if reply.get('data') else reject(status, code)), None
        if 'data' not in reply:
            return Ack(), None
        return Ack('accepted', code='200'), reply['data']

    async def set_position(self, _symbol: str, desired: Row) -> Ack:
        value = 'dual_side' if desired['positionMode'] == 'hedge' else 'single_side'
        ack, data = await self.change('mode', {'position_mode': value})
        if ack.status == 'accepted' and row(data).get('position_mode') != value:
            return Ack()
        return ack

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

        by_side = sides(items, selected, margin_mode)
        self.available_leverage = {}
        for side, item in by_side.items():
            if 'available_lever' in item:
                allowed = item['available_lever']
                if not isinstance(allowed, list):
                    raise ValueError('Invalid HTX leverage choices')
                self.available_leverage[side] = {level(v) for v in allowed}
        return state(
            selected,
            margin_mode,
            level(by_side['long'].get('lever_rate')),
            level(by_side['short'].get('lever_rate')),
        )

    async def set_leverage(self, req: dm.SetLeverage, _target: Row) -> Ack:
        value = level(req.leverage)
        body: Row = {
            'contract_code': req.symbol,
            'margin_mode': req.margin_mode,
            'lever_rate': value,
        }
        if req.position_side != 'both':
            body['position_side'] = req.position_side
        ack, raw = await self.change('lever', body)
        if ack.status != 'accepted':
            return ack
        data = row(raw)
        allowed = (
            ('long', 'short')
            if req.margin_mode == 'cross' and not req.one_way
            else (req.position_side,)
        )
        if (
            data.get('contract_code') != req.symbol
            or data.get('margin_mode') != req.margin_mode
            or data.get('position_side') not in allowed
            or level(data.get('lever_rate')) != value
        ):
            return Ack()
        return ack

    async def collateral(self, req: dm.AdjustIsolatedMargin) -> Row:
        if await active_mode(self.api) != req.position_mode:
            raise ValueError('HTX mode mismatch')
        target = 'both' if req.one_way else req.position_side
        items = await scoped(self.api, 'trade/position/opens', req.symbol)
        item = one(
            [
                i
                for i in items
                if i.get('margin_mode') == 'isolated' and i.get('position_side') == target
            ]
        )
        if item.get('margin_currency') != 'USDT' or item.get('direction') != (
            'buy' if req.position_side == 'long' else 'sell'
        ):
            raise ValueError('Unexpected HTX isolated position')
        return isolated_state(
            decimal_string(item.get('volume')), decimal_string(item.get('margin'))
        )

    async def adjust(self, req: dm.AdjustIsolatedMargin) -> Ack:
        ack, data = await self.change(
            'margin',
            {
                'contract_code': req.symbol,
                'position_side': 'both' if req.one_way else req.position_side,
                'amount': req.amount,
                'type': req.direction,
            },
        )
        return ack if data is None else Ack()
