"""OKX returns native buy and sell capacity in one signed response."""

from typing import TYPE_CHECKING

from votli.core.rest import text
from votli.core.values import Row, number
from votli.exchanges.okx import client as api


if TYPE_CHECKING:
    from votli.products.derivatives import models as dm


async def max_size(req: dm.GetMaxOrderSize) -> Row:
    params = {'instId': req.symbol, 'tdMode': text(req.margin_mode)}
    if req.price is not None:
        params['px'] = str(req.price)
    if req.leverage is not None:
        params['leverage'] = str(req.leverage)
    item = api.one(await api.get(api.MAX_SIZE, api.credentials(), **params))
    if item.get('instId') != req.symbol:
        raise ValueError('Unexpected max-size symbol')
    return {
        'maxBuy': format(number(item.get('maxBuy')), 'f'),
        'maxSell': format(number(item.get('maxSell')), 'f'),
        'marginMode': req.margin_mode,
        'price': req.price,
        'leverage': req.leverage,
        'priceSource': 'provided' if req.price else 'venue_limit',
    }
