"""OKX returns native buy and sell capacity in one signed response."""

from typing import TYPE_CHECKING

from votli.cex.common import Row, number
from votli.cex.okx import client as api
from votli.cex.rest import credential, text


if TYPE_CHECKING:
    from votli import models as m


async def max_size(req: m.GetMaxOrderSize) -> Row:
    params = {'instId': req.symbol, 'tdMode': text(req.margin_mode)}
    if req.price is not None:
        params['px'] = str(req.price)
    if req.leverage is not None:
        params['leverage'] = str(req.leverage)
    item = api.one(await api.get(api.MAX_SIZE, api.Auth(*credential('okx')), **params))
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
