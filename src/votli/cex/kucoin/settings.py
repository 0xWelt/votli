"""Read the native KuCoin position and margin modes before a write."""

from typing import TYPE_CHECKING

from votli.cex.kucoin.client import Client
from votli.cex.rest import row, text
from votli.cex.settings import Settings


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


class NativeSettings(Settings):
    position_product = 'Classic futures'

    async def position_info(self, _symbol: str) -> Row:
        return {'positionMode': await mode(Client())}

    async def margin_info(self, symbol: str) -> Row:
        return {'marginMode': await margin(Client(), symbol)}
