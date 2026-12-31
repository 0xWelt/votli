"""Bounded USDT-M V5 executions and bills. Verify full pages before exporting."""

import time
from asyncio import sleep
from typing import TYPE_CHECKING

from votli import models as m
from votli.cex.common import number, positive
from votli.cex.htx.read import FILL, scoped
from votli.cex.prices import epoch_ms
from votli.cex.rest import decimal_string, fields, text
from votli.cex.runtime import order_id


if TYPE_CHECKING:
    from votli.cex.common import Row
    from votli.cex.htx.client import Client


LIMIT = 100
MAX_REQUESTS = 201


def execution(item: Row) -> Row:
    order_id(str(item.get('order_id')))
    order_id(str(item.get('trade_id')))
    if item.get('side') not in ('buy', 'sell') or item.get('contract_type') != 'swap':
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


async def fetch(api: Client, req: m.GetFillHistory | m.GetBills) -> Row:
    if isinstance(req, m.GetBills):
        path, project = 'account/bills', bill
    else:
        path, project = 'trade/order/details', execution
    calls = 0

    async def window(lo: int, hi: int) -> dict[str, Row]:
        nonlocal calls
        if calls >= MAX_REQUESTS:
            raise ValueError('Excessive HTX history pagination')
        if calls:
            await sleep(0.05)
        calls += 1
        page = await scoped(api, path, req.symbol, start_time=lo, end_time=hi, limit=LIMIT)
        seen = {}
        for item in page:
            key = order_id(str(item.get('id')))
            if key in seen or not lo <= epoch_ms(item.get('created_time')) <= hi:
                raise ValueError('Duplicate or out-of-window HTX record')
            seen[key] = project(item)
        if len(page) < LIMIT:
            return seen
        if len(page) > LIMIT or lo == hi:
            raise ValueError('Cannot verify complete HTX history')
        # Split on time. V5 does not specify whether a cursor includes its starting ID.
        mid = (lo + hi) // 2
        left = await window(lo, mid)
        right = await window(mid + 1, hi)
        result = left | right
        if left.keys() & right.keys() or any(result.get(k) != v for k, v in seen.items()):
            raise ValueError('Inconsistent HTX history pages')
        return result

    end = time.time_ns() // 1_000_000
    start = end - 48 * 3_600_000 + 1
    records = await window(start, end)
    data = sorted(records.values(), key=lambda i: epoch_ms(i['created_time']), reverse=True)
    if isinstance(req, m.GetFillHistory) and len(
        {(str(i['trade_id']), str(i['order_id'])) for i in data}
    ) != len(data):
        raise ValueError('Duplicate HTX fill')
    return {
        'source': '/v5/' + path,
        'scope': 'contract',
        'kind': req.kind,
        'startMs': start,
        'endMs': end + 1,
        'count': len(data),
        'data': data,
    }
