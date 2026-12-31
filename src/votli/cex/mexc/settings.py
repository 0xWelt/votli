"""Read the selected MEXC position mode and existing directional leverage."""

from typing import TYPE_CHECKING

from votli.cex.common import number
from votli.cex.mexc import read
from votli.cex.mexc.client import Client
from votli.cex.rest import decimal_string, one, rows
from votli.cex.settings import Settings, order_margin, state


if TYPE_CHECKING:
    from votli.cex.common import Row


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
    position_product = 'USDT perpetual'

    def __init__(self) -> None:
        self.api = Client()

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
