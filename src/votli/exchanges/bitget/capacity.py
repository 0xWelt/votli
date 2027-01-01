"""Bitget returns estimated opening size for a specific side and order type."""

from typing import TYPE_CHECKING

from votli.core.rest import row, text
from votli.core.values import Row, number
from votli.exchanges.bitget.client import Client


if TYPE_CHECKING:
    from votli.products.derivatives import models as dm


async def max_size(req: dm.GetMaxOrderSize) -> Row:
    order_type = 'limit' if req.price is not None else 'market'
    params = {
        'symbol': req.symbol,
        'marginCoin': 'USDT',
        'posSide': text(req.position_side),
        'orderType': order_type,
    }
    if req.price is not None:
        params['openPrice'] = str(req.price)
    item = row(await Client().get('account/max-open', **params))
    if (
        item.get('symbol', req.symbol) != req.symbol
        or item.get('posSide', req.position_side) != req.position_side
    ):
        raise ValueError('Unexpected maximum open size')
    return {
        'maxOpen': format(number(item.get('maxOpen')), 'f'),
        'orderType': order_type,
        'positionSide': req.position_side,
        'price': req.price,
    }
