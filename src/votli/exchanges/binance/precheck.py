"""Dedicated signed Binance tests. Never send to a matching endpoint."""

from typing import TYPE_CHECKING
from urllib.parse import parse_qsl

from votli.core.errors import RejectedError
from votli.core.values import Row, number, positive
from votli.exchanges.binance import client as api
from votli.exchanges.binance import intent, market, preflight
from votli.products.market.expiry import active


if TYPE_CHECKING:
    from votli.products.derivatives import models as dm


def simulated(data: Row, order: Row) -> None:
    if (
        data.get('symbol') != order['symbol']
        or data.get('clientOrderId') != order['newClientOrderId']
        or data.get('side') != order['side']
        or data.get('positionSide') != order['positionSide']
        or data.get('type') != order['type']
        or data.get('status') != 'NEW'
        or number(data.get('executedQty')) != 0
        or positive(data.get('origQty')) != positive(order['quantity'])
        or ('price' in order and positive(data.get('price')) != positive(order['price']))
        or (
            'selfTradePreventionMode' in order
            and data.get('selfTradePreventionMode') != order['selfTradePreventionMode']
        )
        or data.get('priceMatch', 'NONE') != order.get('priceMatch', 'NONE')
        or ('timeInForce' in order and data.get('timeInForce') != order['timeInForce'])
        or ('goodTillDate' in order and str(data.get('goodTillDate')) != order['goodTillDate'])
        or (order.get('reduceOnly') == 'true' and data.get('reduceOnly') is not True)
    ):
        raise ValueError('Inconsistent Binance test result')


async def verify(auth: api.BinanceAuth, params: Row, *, cash: bool) -> Row:
    endpoint = api.SPOT_TEST if cash else api.FUTURES_TEST
    reply = await api.request(endpoint, auth, **params)
    data = reply.data
    if reply.status != 200 or not isinstance(data, dict) or 'code' in data:
        raise RejectedError('Binance order test failed')
    order: Row = dict(parse_qsl(api.encode(params)))
    if cash:
        if data != {}:
            raise ValueError('Unexpected Binance spot test result')
    else:
        simulated(data, order)
    return {
        'source': endpoint.path,
        'order': order,
        'matchingEngine': False,
        'formatTestOnly': True,
    }


async def contract(req: dm.PlaceOrder, product: str) -> Row:
    items = intent.identified(req)
    terms = await market.check(req.symbol, req.action, items)
    auth = api.credentials()
    _, endpoint, params = await preflight.prepare(auth, req, items, terms)
    if endpoint != api.PLACE:
        raise ValueError('Expected a single Binance USD-M order')
    if product == 'usdt_futures':
        active(terms.get('deliveryDate'))
    return await verify(auth, params, cash=False)
