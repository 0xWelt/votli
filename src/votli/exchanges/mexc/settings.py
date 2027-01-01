"""Read the selected MEXC position mode and existing directional leverage."""

from typing import TYPE_CHECKING

from votli.core.rest import decimal_string, one, row, rows
from votli.core.values import number, positive
from votli.exchanges.mexc import read
from votli.exchanges.mexc.client import Client, rejection
from votli.products.derivatives.settings import Settings, isolated_state, order_margin, state
from votli.products.receipts import Ack, order_id


if TYPE_CHECKING:
    from votli.core.values import Row
    from votli.products.derivatives import models as dm


async def active_mode(api: Client) -> str:
    value = await api.read('position/position_mode')
    if type(value) is not int or value not in (1, 2):
        raise ValueError('Unknown MEXC position mode')
    return 'hedge' if value == 1 else 'one-way'


async def levels(api: Client, symbol: str) -> list[Row]:
    data = rows(await api.read('position/leverage', symbol=symbol))
    if any(i.get('symbol', symbol) != symbol for i in data):
        raise ValueError('Unexpected MEXC leverage symbol')
    return data


def current(items: list[Row], side: int, margin: int) -> int:
    item = one([i for i in items if i.get('positionType') == side and i.get('openType') == margin])
    value = item.get('leverage')
    if type(value) is not int or value < 1 or item.get('limitBySys') is True:
        raise ValueError('Missing or restricted MEXC leverage')
    return value


class NativeSettings(Settings):
    margin_field = 'im'
    position_id: int | None = None
    position_product = 'MEXC futures'
    position_warning = ' Requires no active orders, plans or open positions across the product.'

    def __init__(self) -> None:
        self.api = Client()

    async def change(self, route: str, payload: Row) -> Ack:
        status, raw = await self.api.contract('position/' + route, payload)
        reply = row(raw)
        code = reply.get('code')
        if status != 200 or reply.get('success') is not True or type(code) is not int or code != 0:
            return Ack() if reply.get('data') else rejection(reply, status)
        if reply.get('data') is not None or any(
            k in reply and reply[k] != v for k, v in payload.items()
        ):
            return Ack()
        return Ack('accepted', code='0')

    async def collateral(self, req: dm.AdjustIsolatedMargin) -> Row:
        if await active_mode(self.api) != req.position_mode:
            raise ValueError('MEXC position mode mismatch')
        items = await read.positions(self.api, req.symbol)
        direction = 1 if req.position_side == 'long' else 2
        if req.one_way and len(items) != 1:
            raise ValueError('Ambiguous MEXC net position')
        pos = one(
            [i for i in items if i.get('positionType') == direction and i.get('openType') == 1]
        )
        if (
            any(type(pos.get(k)) is not int for k in ('state', 'positionType', 'openType'))
            or pos.get('state') != 1
        ):
            raise ValueError('Inactive MEXC isolated position')
        target = int(order_id(decimal_string(pos.get('positionId'))))
        if self.position_id is not None and target != self.position_id:
            raise ValueError('MEXC position changed')
        self.position_id = target
        return isolated_state(decimal_string(pos.get('holdVol')), decimal_string(pos.get('im')))

    async def adjust(self, req: dm.AdjustIsolatedMargin) -> Ack:
        if self.position_id is None:
            raise ValueError('Unverified MEXC position')
        return await self.change(
            'change_margin',
            {
                'positionId': self.position_id,
                'amount': positive(req.amount),
                'type': 'ADD' if req.direction == 'add' else 'SUB',
            },
        )

    async def set_position(self, _symbol: str, desired: Row) -> Ack:
        return await self.change(
            'change_position_mode', {'positionMode': 1 if desired['positionMode'] == 'hedge' else 2}
        )

    async def position_info(self, _symbol: str) -> Row:
        return {'positionMode': await active_mode(self.api)}

    async def margin_info(self, symbol: str) -> Row:
        active = set()
        for item in await read.positions(self.api, symbol):
            kind = item.get('openType')
            state = item.get('state')
            if (
                type(kind) is not int
                or kind not in (1, 2)
                or type(state) is not int
                or state not in (1, 2)
            ):
                raise ValueError('Unexpected MEXC margin or position state')
            if number(decimal_string(item.get('holdVol'))):
                active.add('isolated' if kind == 1 else 'cross')
        return order_margin(active)

    async def leverage(self, symbol: str, margin_mode: str) -> Row:
        mode = await active_mode(self.api)
        items = await levels(self.api, symbol)
        kind = 1 if margin_mode == 'isolated' else 2
        return state(mode, margin_mode, current(items, 1, kind), current(items, 2, kind))
