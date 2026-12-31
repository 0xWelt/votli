"""Read the native KuCoin position and margin modes before a write."""

from typing import TYPE_CHECKING

from votli.cex.common import number, positive
from votli.cex.kucoin import read
from votli.cex.kucoin.client import Client
from votli.cex.rest import decimal_string, row, text
from votli.cex.settings import Settings, leverage, state


if TYPE_CHECKING:
    from votli.cex.common import Row


async def mode(api: Client) -> str:
    value = row(await api.get('/api/v2/position/getPositionMode')).get('positionMode')
    if type(value) is not int or value not in (0, 1):
        raise ValueError('Unknown KuCoin position mode')
    return 'hedge' if value else 'one-way'


async def margin(api: Client, symbol: str) -> str:
    item = row(await api.get('/api/v2/position/getMarginMode', symbol=symbol))
    if item.get('symbol') != symbol or item.get('marginMode') not in ('ISOLATED', 'CROSS'):
        raise ValueError('Unknown KuCoin margin mode')
    return text(item['marginMode']).lower()


def isolated_leverage(selected: str, items: list[Row]) -> Row:
    result: Row = {
        'positionMode': selected,
        'marginMode': 'isolated',
        'leverageSource': 'open_position',
        'long': None,
        'short': None,
    }
    allowed = ('BOTH',) if selected == 'one-way' else ('LONG', 'SHORT')
    seen = set()
    for item in items:
        side = text(item.get('positionSide'))
        if (
            side not in allowed
            or side in seen
            or item.get('crossMode') is not False
            or item.get('marginMode', 'ISOLATED') != 'ISOLATED'
        ):
            raise ValueError('Unexpected KuCoin isolated position')
        seen.add(side)
        qty = decimal_string(item.get('currentQty'))
        size = number(qty.removeprefix('-'))
        if size % 1 or item.get('isOpen') is not bool(size):
            raise ValueError('Invalid KuCoin isolated size')
        if not size:
            continue
        if side == 'BOTH':
            side = 'SHORT' if qty.startswith('-') else 'LONG'
        result[side.lower()] = leverage(positive(decimal_string(item.get('leverage'))))
    return result


class NativeSettings(Settings):
    position_product = 'Classic futures'

    async def position_info(self, _symbol: str) -> Row:
        return {'positionMode': await mode(Client())}

    async def margin_info(self, symbol: str) -> Row:
        return {'marginMode': await margin(Client(), symbol)}

    async def leverage(self, symbol: str, margin_mode: str) -> Row:
        api = Client()
        selected = await mode(api)
        if await margin(api, symbol) != margin_mode:
            raise ValueError('Inactive KuCoin margin mode')
        if margin_mode == 'isolated':
            return isolated_leverage(selected, await read.positions(api, symbol))
        item = row(await api.get('/api/v2/getCrossUserLeverage', symbol=symbol))
        if item.get('symbol') != symbol:
            raise ValueError('Unexpected KuCoin leverage symbol')
        multiple = positive(decimal_string(item.get('leverage')))
        return state(selected, margin_mode, multiple, multiple) | {
            'leverageSource': 'symbol_setting'
        }
