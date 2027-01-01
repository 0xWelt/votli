"""Two independent V3 cancellation scopes. No escalation from IDs to a whole symbol."""

from typing import TYPE_CHECKING, Literal

from votli.core import models as m
from votli.core.errors import UnsupportedError
from votli.core.events import emit
from votli.core.rest import json_body, row, rows, text
from votli.exchanges.aster import auth, market, read, trade
from votli.products.native import batch_result


if TYPE_CHECKING:
    from votli.core.values import Row
    from votli.products.native import Send


class CancelAllOrders(m.Write, m.Symbol, auth.Auth):
    """Cancel every open order for one exact symbol, including protective orders."""

    order_kind: Literal['all']


type Request = trade.CancelOrder | CancelAllOrders


def selectors(req: Request, *, cash: bool) -> tuple[str, Row]:
    data: Row = {'symbol': market.token(req.symbol)}
    if isinstance(req, CancelAllOrders):
        return 'allOpenOrders', data
    if cash or not req.order_ids:
        raise UnsupportedError('Aster ID batches require futures', capability='cancel_limit')
    data['orderIdList'] = json_body([read.order_id(oid) for oid in req.order_ids])
    return 'batchOrders', data


async def prepare(req: Request, *, cash: bool) -> Row:
    path, data = selectors(req, cash=cash)
    if not cash and not req.symbol.endswith('USDT'):
        raise ValueError('Expected an exact USDT contract')
    if req.check or req.submit:
        await market.trading_instrument(req.symbol, cash=cash)
    product = 'spot' if cash else 'usdt_perpetual'
    return {
        'address': req.address,
        'signer': req.signer,
        'instId': req.symbol,
        'method': 'DELETE',
        'path': path,
        'order': data,
        'scope': 'symbol' if isinstance(req, CancelAllOrders) else 'order_ids',
        'instrumentChecked': req.check or req.submit,
        'warning': 'All open orders for this symbol can be canceled, including new and protective orders.'
        if isinstance(req, CancelAllOrders)
        else 'Only the listed order IDs. Check any affected protection.',
        'lookup': f'vt --venue aster --product {product} trade get-open-orders --symbol {req.symbol} --address {req.address} --signer {req.signer}',
    }


def batch(req: trade.CancelOrder, raw: object, remaining: set[str]) -> Row:
    ids = req.order_ids or ()
    found: dict[str, Row] = {}
    errors = 0
    for entry in rows(raw):
        if (
            entry.get('code') in (-2011, -2013)
            and type(entry['code']) is int
            and not entry.keys() & {'orderId', 'status', 'clientOrderId'}
        ):
            errors += 1
            continue
        req.check_scope(entry)
        item = read.order(entry, req.symbol, cash=False)
        oid = text(item['orderId'])
        if oid not in ids or oid in found or 'code' in entry:
            return {}
        state = (
            'accepted' if item['nativeStatus'] == 'CANCELED' and oid not in remaining else 'unknown'
        )
        found[oid] = item | {'status': state}
    if len(found) + errors > len(ids):
        return {}
    missing = 'rejected' if len(found) + errors == len(ids) else 'unknown'
    return batch_result([found.get(key, {'orderId': key, 'status': missing}) for key in ids])


async def authorize(req: Request, *, cash: bool) -> Send:
    path, data = selectors(req, cash=cash)
    scope = auth.Signatures(req)
    opened = await read.pending(scope.fresh(), req.symbol, cash=cash)
    selected = set(req.order_ids or ()) if isinstance(req, trade.CancelOrder) else set()
    before = [item for item in opened if not selected or item['orderId'] in selected]
    if (
        not before
        or (selected and len(before) != len(selected))
        or any(item['nativeStatus'] not in ('NEW', 'PARTIALLY_FILLED') for item in before)
    ):
        raise ValueError('Cannot verify every cancellation target')
    emit(current=before, change=data)
    signed = auth.authorize(scope.write(), 'DELETE', path, data, cash=cash)

    async def send() -> Row:
        status, raw = await signed.send()
        if status != 200:
            return {}
        after = await read.pending(scope.fresh(), req.symbol, cash=cash)
        remaining = {text(item['orderId']) for item in after}
        if isinstance(req, trade.CancelOrder):
            result = batch(req, raw, remaining)
            remaining &= selected
        else:
            response = row(raw)
            req.check_scope(response)
            if (
                type(response.get('code')) is not int
                or response['code'] != 200
                or response.get('symbol', req.symbol) != req.symbol
            ):
                return {}
            result = {'status': 'partial' if remaining else 'accepted'}
        return result | {'remainingOrderIds': sorted(remaining), 'scopeEmpty': not remaining}

    return send
