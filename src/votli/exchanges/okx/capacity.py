"""OKX returns native buy and sell capacity in one signed response."""

from typing import TYPE_CHECKING

from votli.core.rest import text
from votli.core.values import Row, number
from votli.exchanges.okx import client as api
from votli.exchanges.okx.order import instrument_type, product_name
from votli.exchanges.okx.settings import inverse_config


if TYPE_CHECKING:
    from votli.products.derivatives import models as dm


async def max_size(req: dm.GetMaxOrderSize) -> Row:
    params = {'instId': req.symbol, 'tdMode': text(req.margin_mode)}
    if req.price is not None:
        params['px'] = str(req.price)
    if req.leverage is not None:
        params['leverage'] = str(req.leverage)
    auth = api.credentials()
    context: Row = {}
    if product_name(req.symbol).startswith('coin_'):
        position, level = await inverse_config(auth, params['tdMode'], req.operation)
        context = {
            'positionMode': position,
            'accountLevel': level,
            'settle': req.symbol.partition('-')[0],
        }
    item = api.one(await api.get(api.MAX_SIZE, auth, **params))
    if context and (
        item.get('ccy', '') not in ('', context['settle'])
        or item.get('tdMode', req.margin_mode) != req.margin_mode
        or item.get('instType', instrument_type(req.symbol)) != instrument_type(req.symbol)
    ):
        raise ValueError('Unexpected inverse order capacity')
    if item.get('instId') != req.symbol:
        raise ValueError('Unexpected max-size symbol')
    return context | {
        'maxBuy': format(number(item.get('maxBuy')), 'f'),
        'maxSell': format(number(item.get('maxSell')), 'f'),
        'marginMode': req.margin_mode,
        'price': req.price,
        'leverage': req.leverage,
        'priceSource': 'provided' if req.price else 'venue_limit',
    }
