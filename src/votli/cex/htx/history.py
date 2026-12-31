"""Bounded USDT-M V5 execution history. Verify full pages before exporting."""

import time
from asyncio import sleep
from typing import TYPE_CHECKING

from votli.cex.common import number, positive
from votli.cex.htx.read import FILL, scoped
from votli.cex.prices import epoch_ms
from votli.cex.rest import decimal_string, fields, text
from votli.cex.runtime import order_id


if TYPE_CHECKING:
    from votli import models as m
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


async def fills(api: Client, req: m.GetFillHistory) -> Row:
    path = 'trade/order/details'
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
                raise ValueError('Duplicate or out-of-window HTX execution')
            seen[key] = execution(item)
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
    if len({(str(i['trade_id']), str(i['order_id'])) for i in data}) != len(data):
        raise ValueError('Duplicate HTX fill')
    return {
        'source': '/v5/' + path,
        'kind': req.kind,
        'startMs': start,
        'endMs': end + 1,
        'count': len(data),
        'data': data,
    }
