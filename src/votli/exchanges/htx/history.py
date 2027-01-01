"""Bounded USDT-M V5 executions, orders and bills. Verify full pages before exporting."""

import time
from asyncio import sleep
from typing import TYPE_CHECKING

from votli.core import models as m
from votli.core.rest import decimal_string, fields, text
from votli.core.values import epoch_ms, number, positive
from votli.exchanges.htx.read import ALGO, FILL, ORDER, scoped
from votli.products.derivatives import models as dm
from votli.products.order_history import lookups
from votli.products.receipts import order_id


if TYPE_CHECKING:
    from collections.abc import Callable

    from votli.core.values import Row
    from votli.exchanges.htx.client import Client


LIMIT = 100
MAX_REQUESTS = 201


def execution(item: Row) -> Row:
    order_id(str(item.get('order_id')))
    order_id(str(item.get('trade_id')))
    if item.get('side') not in ('buy', 'sell'):
        raise ValueError('Unexpected HTX execution')
    positive(decimal_string(item.get('trade_price')))
    positive(decimal_string(item.get('trade_volume')))
    number(decimal_string(item.get('trade_fee')).removeprefix('-'))
    text(item.get('fee_currency'))
    return fields(item, FILL + ' id contract_type updated_time order_type trade_turnover')


def bill(item: Row) -> Row:
    if item.get('currency') != 'USDT' or item.get('margin_mode') not in ('cross', 'isolated'):
        raise ValueError('Unexpected HTX settlement')
    amount = decimal_string(item.get('amount'))
    number(amount.removeprefix('-'))
    code = order_id(str(item.get('type')))
    match code:
        case '30' | '31':
            category = 'funding'
        case '5' | '6' | '7' | '8' | '11' | '141':
            category = 'fee'
        case '3' | '4' | '9' | '10' | '12' | '13' | '46' | '47':
            category = 'position_close'
        case '16' | '17':
            category = 'settlement'
        case _:
            category = 'other'
    return fields(item, 'id type currency contract_code margin_mode created_time') | {
        'category': category,
        'amount': amount,
    }


def order(item: Row) -> Row:
    oid = order_id(str(item.get('order_id')))
    status = item.get('state')
    quantity = positive(decimal_string(item.get('volume')))
    filled = number(decimal_string(item.get('trade_volume')))
    if (
        status not in ('filled', 'canceled', 'partially_canceled')
        or filled > quantity
        or (status == 'filled' and filled != quantity)
        or item.get('side') not in ('buy', 'sell')
    ):
        raise ValueError('Invalid HTX terminal order')
    return fields(item, ORDER + ' id cancel_volume cancel_reason fee fee_currency profit') | {
        'ordId': oid
    }


def strategy(item: Row) -> Row:
    oid = order_id(str(item.get('algo_id')))
    if item.get('state') not in ('effective', 'canceled', 'failed') or item.get('side') not in (
        'buy',
        'sell',
    ):
        raise ValueError('Invalid HTX terminal strategy')
    symbol = text(item.get('contract_code'))
    child = str(item.get('relation_order_id') or '')
    linked = [order_id(child)] if child not in ('', '0', '-1') else []
    product = 'usdt_futures' if '-USDT-' in symbol else 'usdt_perpetual'
    return fields(item, ALGO + ' id') | {
        'algoId': oid,
        'orderLookups': lookups('htx', symbol, linked, product=product),
    }


def streams(req: m.Archive) -> tuple[str, Callable[[Row], Row], list[Row]]:
    if isinstance(req, m.GetBills):
        return 'account/bills', bill, [{}]
    if isinstance(req, m.GetFillHistory):
        return 'trade/order/details', execution, [{}]
    if isinstance(req, m.GetOrderHistory):
        modes = ['cross'] if '-USDT-' in req.symbol else ['cross', 'isolated']
        return 'trade/order/history', order, [{'margin_mode': mode} for mode in modes]
    if isinstance(req, dm.GetAlgoOrderHistory):
        return (
            'algo/order/history',
            strategy,
            [{'type': name} for name in ('tp', 'sl', 'tpsl', 'trigger', 'trailing_stop')],
        )
    raise ValueError('Unexpected HTX history scope')


def verify(item: Row, req: m.Archive, params: Row) -> None:
    if any(item.get(k) != v for k, v in params.items()):
        raise ValueError('Unexpected HTX order filter')
    if '-USDT-' in req.symbol and item.get('margin_mode', 'cross') != 'cross':
        raise ValueError('Unexpected HTX delivery margin mode')
    if isinstance(req, (m.GetFillHistory, m.GetOrderHistory)) and 'contract_type' not in item:
        raise ValueError('Missing HTX contract type')
    if isinstance(req, (dm.GetAlgoOrderHistory, m.GetOrderHistory)) and (
        item.get('margin_mode') not in ('cross', 'isolated')
        or epoch_ms(item.get('updated_time')) < epoch_ms(item.get('created_time'))
    ):
        raise ValueError('Unexpected HTX order time or margin mode')


async def fetch(api: Client, req: m.Archive) -> Row:
    path, project, filters = streams(req)
    calls = 0

    async def window(lo: int, hi: int, params: Row) -> dict[str, Row]:
        nonlocal calls
        if calls >= MAX_REQUESTS:
            raise ValueError('Excessive HTX history pagination')
        if calls:
            await sleep(0.05)
        calls += 1
        page = await scoped(
            api, path, req.symbol, start_time=lo, end_time=hi, limit=LIMIT, **params
        )
        seen = {}
        for item in page:
            key = order_id(str(item.get('id')))
            if key in seen or not lo <= epoch_ms(item.get('created_time')) <= hi:
                raise ValueError('Duplicate or out-of-window HTX record')
            verify(item, req, params)
            seen[key] = project(item)
        if len(page) < LIMIT:
            return seen
        if len(page) > LIMIT or lo == hi:
            raise ValueError('Cannot verify complete HTX history')
        # Split on time. V5 does not specify whether a cursor includes its starting ID.
        mid = (lo + hi) // 2
        left = await window(lo, mid, params)
        right = await window(mid + 1, hi, params)
        result = left | right
        if left.keys() & right.keys() or any(result.get(k) != v for k, v in seen.items()):
            raise ValueError('Inconsistent HTX history pages')
        return result

    end = time.time_ns() // 1_000_000
    start = end - 48 * 3_600_000 + 1
    if isinstance(req, m.WindowedArchive) and (interval := req.window()):
        start, end = interval[0], interval[1] - 1
    records: dict[str, Row] = {}
    for params in filters:
        page = await window(start, end, params)
        if records.keys() & page.keys():
            raise ValueError('Overlapping HTX history filters')
        records.update(page)
    data = sorted(records.values(), key=lambda i: epoch_ms(i['created_time']), reverse=True)
    if isinstance(req, m.GetFillHistory) and len(
        {(str(i['trade_id']), str(i['order_id'])) for i in data}
    ) != len(data):
        raise ValueError('Duplicate HTX fill')
    extra: Row = {}
    if isinstance(req, (m.GetOrderHistory, dm.GetAlgoOrderHistory)):
        native = 'ordId' if isinstance(req, m.GetOrderHistory) else 'algoId'
        if len({i[native] for i in data}) != len(data):
            raise ValueError('Duplicate HTX history identity')
        extra = {
            'filters': filters,
            'warning': 'Terminal records in the selected window. Check linked orders and fills to verify execution.',
        }
    return {
        **extra,
        'source': '/v5/' + path,
        'scope': 'contract',
        'kind': req.kind,
        'startMs': start,
        'endMs': end + 1,
        'count': len(data),
        'data': data,
    }
