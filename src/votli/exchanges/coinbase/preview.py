"""Whitelist cash estimates and keep trading references out of previews."""

from typing import TYPE_CHECKING

from votli.core.errors import RejectedError
from votli.core.rest import signed_metric
from votli.core.values import number, positive
from votli.exchanges.coinbase.client import PATH, success


if TYPE_CHECKING:
    from votli.core.values import Row
    from votli.exchanges.coinbase.client import Client
    from votli.products.spot import models as s


WARNINGS = {
    'BIG_ORDER',
    'SMALL_ORDER',
    'DURATION_EXTENDED_BY_MARKET_CLOSE',
    'OPEN_ORDERS_EXCEED_COMPLIANCE_PURCHASE_LIMIT_MAY_CANCEL',
}


def amounts(data: Row) -> Row:
    fields = 'order_total commission_total quote_size base_size best_bid best_ask slippage'
    values: Row = {k: signed_metric(data.get(k)) for k in fields.split()}
    positive(values['order_total'])
    number(values['commission_total'])
    return values


async def order(api: Client, req: s.PlaceOrder, payload: Row) -> Row:
    path = 'orders/preview'
    data = success(*await api.post(path, payload))
    if data.get('errs') != []:
        raise RejectedError('Coinbase order preview failed')
    warnings = data.get('warning')
    if (
        not isinstance(warnings, list)
        or any(not isinstance(w, str) for w in warnings)
        or data.get('product_id', req.symbol) != req.symbol
        or data.get('side', payload['side']) != payload['side']
        or 'order_id' in data
        or 'success' in data
        or 'success_response' in data
        or type(data.get('is_max')) is not bool
    ):
        raise ValueError('Unexpected Coinbase order preview')
    values = amounts(data)
    positive(values['base_size'])
    positive(values['quote_size'])
    if positive(values[req.unit + '_size']) != positive(req.quantity):
        raise ValueError('Unexpected Coinbase preview size')
    return {
        'source': PATH + path,
        'order': payload,
        'estimate': values,
        'isMax': data['is_max'],
        'warnings': [w if w in WARNINGS else 'UNKNOWN' for w in warnings],
    }


async def edit(api: Client, req: s.AmendOrder, current: Row, payload: Row) -> Row:
    positive(current.get('limit_price'))
    if type(current.get('post_only', False)) is not bool:
        raise ValueError('Invalid maker policy')
    path = 'orders/edit_preview'
    data = success(*await api.post(path, payload))
    if (
        data.get('errors') != []
        or data.get('errs')
        or 'success' in data
        or 'success_response' in data
        or data.get('order_id', req.order_id) != req.order_id
        or data.get('product_id', req.symbol) != req.symbol
    ):
        raise RejectedError('Coinbase edit preview failed')
    values = amounts(data)
    values['average_filled_price'] = signed_metric(data.get('average_filled_price'))
    if values['base_size'] is not None and positive(values['base_size']) != positive(req.quantity):
        raise ValueError('Inconsistent Coinbase edit preview size')
    return {
        'source': PATH + path,
        'ordId': req.order_id,
        'change': payload,
        'quantityUnit': 'base',
        'current': {
            k: current.get(k)
            for k in ('side', 'state', 'sz', 'accFillSz', 'limit_price', 'post_only')
        },
        'estimate': values,
    }
