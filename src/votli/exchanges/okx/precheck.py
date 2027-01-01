"""Signed, non-executing OKX order margin changes."""

import re
from typing import TYPE_CHECKING

from votli.core.errors import RejectedError, UnsupportedError
from votli.core.rest import json_body, one, rows, signed_metric
from votli.exchanges.okx import client as api
from votli.exchanges.okx import plans, queries


if TYPE_CHECKING:
    from votli.core.values import Row
    from votli.products.derivatives import models as dm


FIELDS = (
    'adjEq adjEqChg imr imrChg mmr mmrChg mgnRatio mgnRatioChg availBal availBalChg '
    'liqPx liqPxDiff liqPxDiffRatio posBal posBalChg liab liabChg'
)


def level(config: Row) -> str:
    value = config.get('acctLv')
    if not isinstance(value, str) or value not in ('3', '4'):
        raise UnsupportedError(
            'OKX precheck requires multi-currency or portfolio margin', capability='order_precheck'
        )
    return value


async def margin(auth: api.Auth, account_level: str, order: Row) -> Row:
    response = await api.transport(api.PRECHECK, auth, json_body(order).encode())
    code = api.code(response.get('code'))
    if code != '0':
        raise RejectedError(f'OKX code={code}')
    item = one(rows(response.get('data')))
    metrics: Row = {key: signed_metric(item.get(key)) for key in FIELDS.split()}
    if (
        any(metrics[key] is None for key in ('imr', 'imrChg', 'mmr', 'mmrChg'))
        or item.get('instId', order['instId']) != order['instId']
        or item.get('ordId') not in (None, '')
    ):
        raise ValueError('Invalid OKX precheck estimate')
    currency = item.get('liabChgCcy')
    if currency not in (None, ''):
        if not isinstance(currency, str) or not re.fullmatch('[A-Z0-9]{1,32}', currency):
            raise ValueError('Invalid liability currency')
        metrics['liabChgCcy'] = currency
    return {
        'source': api.PRECHECK,
        'accountLevel': account_level,
        'order': order,
        'marginCurrency': 'USD',
        'estimate': metrics,
    }


async def estimate(request: dm.PlaceOrder) -> Row:
    if request.client_id is not None or request.tp_pct is not None or request.sl_pct is not None:
        raise UnsupportedError(
            'OKX precheck excludes client IDs and percentage protection',
            capability='order_precheck',
        )
    terms = await queries.product(request.symbol, request.action)
    order = one(plans.targets(request, terms))
    # Fixed placement policy is outside the documented precheck parameters.
    if order.pop('stpMode') != 'cancel_taker':
        raise ValueError('Unexpected self-trade policy')
    auth = api.credentials()
    config = api.one(await api.get(api.CONFIG, auth))
    account_level = level(config)
    if account_level == '4' and (not request.one_way or 'reduceOnly' in order):
        raise UnsupportedError('Unsupported portfolio precheck mode', capability='order_precheck')
    await queries.check_mode(request, auth, config)
    if request.action == 'close':
        await queries.check_close(request.symbol, auth, order)
    return await margin(auth, account_level, order) | {'notEvaluated': ['stpMode']}
