"""Delivery lists differ from perpetual time-range APIs. Fail on unverified pagination."""

from asyncio import sleep
from typing import TYPE_CHECKING

from votli import models as m
from votli.cex import order_history
from votli.cex.common import number, positive
from votli.cex.gate import read
from votli.cex.gate.client import DELIVERY
from votli.cex.prices import epoch_ms
from votli.cex.rest import decimal_string, fields, rows, text
from votli.cex.runtime import order_id


if TYPE_CHECKING:
    from votli.cex.common import Row
    from votli.cex.gate.client import Client


LIMIT = 100
MAX_PAGES = 100


def stamp(item: Row, key: str) -> int:
    return epoch_ms(int(number(decimal_string(item.get(key))) * 1000))


async def paged(api: Client, path: str, params: Row) -> list[Row]:
    result: dict[str, Row] = {}
    for offset in range(0, LIMIT * MAX_PAGES, LIMIT):
        if offset:
            await sleep(0.11)
        page = rows(await api.get(path, **params, limit=LIMIT, offset=offset))
        if len(page) > LIMIT:
            raise ValueError('Too many delivery records')
        for item in page:
            key = read.order_id(item)
            if key in result:
                raise ValueError('Duplicate Gate delivery record')
            result[key] = item
        if len(page) < LIMIT:
            if offset:
                head = rows(await api.get(path, **params, limit=LIMIT, offset=0))
                if head != list(result.values())[:LIMIT]:
                    raise ValueError('Gate delivery list changed during pagination')
            return list(result.values())
    raise ValueError('Gate delivery pagination limit exceeded')


async def orders(api: Client, req: m.GetOrderHistory | m.GetAlgoOrderHistory) -> Row:
    algo = isinstance(req, m.GetAlgoOrderHistory)
    path = 'price_orders' if algo else 'orders'
    start, end = order_history.recent()
    data = []
    for item in await paged(api, path, {'contract': req.symbol, 'status': 'finished'}):
        if item.get('status') != 'finished' or str(item.get('settle', 'USDT')).upper() != 'USDT':
            raise ValueError('Unexpected Gate delivery order')
        record = read.historical_order(
            item, req.symbol, 'trigger' if algo else 'orders', 'usdt_futures'
        )
        if start <= epoch_ms(record['cTime']) < end:
            data.append(record)
    return order_history.report(
        req.symbol,
        data,
        (start, end),
        source=DELIVERY + path,
        scope='finished',
        kind=req.kind,
        warning='Finished strategies only. Verify child orders and fills separately.'
        if algo
        else 'Finished orders by creation time. Gate removes unfilled cancellations after ten minutes.',
    ) | {'settle': 'USDT'}


async def bills(api: Client, symbol: str, start: int, end: int) -> list[Row]:
    # No contract filter on account_book. Only retain rows with a native attribution.
    requests = 0

    async def window(lo: int, hi: int) -> dict[str, Row]:
        nonlocal requests
        if requests >= MAX_PAGES:
            raise ValueError('Excessive delivery account pages')
        if requests:
            await sleep(0.11)
        requests += 1
        page = rows(await api.get('account_book', **{'from': lo, 'to': hi, 'limit': LIMIT}))
        data = {}
        for item in page:
            if item.get('contract') != symbol:
                continue
            key = read.order_id(item)
            if key in data or not lo <= stamp(item, 'time') // 1000 <= hi:
                raise ValueError('Invalid Gate delivery ledger record')
            number(decimal_string(item.get('change')).removeprefix('-'))
            text(item.get('type'))
            data[key] = item
        if len(page) < LIMIT:
            return data
        if len(page) > LIMIT or lo == hi:
            raise ValueError('Unverifiable delivery account window')
        mid = (lo + hi) // 2
        left = await window(lo, mid)
        right = await window(mid + 1, hi)
        full = left | right
        if left.keys() & right.keys() or any(full.get(k) != v for k, v in data.items()):
            raise ValueError('Inconsistent Gate delivery ledger')
        return full

    return list((await window(start // 1000, (end - 1) // 1000)).values())


async def fetch(api: Client, req: m.Archive) -> Row:
    if api.prefix != DELIVERY:
        raise ValueError('Expected Gate USDT delivery')
    if isinstance(req, (m.GetOrderHistory, m.GetAlgoOrderHistory)):
        return await orders(api, req)
    start, end = order_history.recent()
    info: Row = {}
    if isinstance(req, m.GetBills):
        path, key, columns = 'account_book', 'time', read.BILL
        records = await bills(api, req.symbol, start, end)
        info = {
            'scope': 'contract_attributed',
            'warning': 'Only entries explicitly attributed to this series by Gate. Unassigned account entries are excluded.',
        }
    elif isinstance(req, m.GetPositionHistory):
        path, key, columns = 'position_close', 'time', read.CLOSED
        start, end = req.window() or (start, end)
        records = rows(await api.get(path, contract=req.symbol, limit=LIMIT))
        if len(records) >= LIMIT:
            raise ValueError(
                'Gate delivery close history has no pagination. Cannot verify a full response.'
            )
    else:
        path, key, columns = 'my_trades', 'create_time', read.FILL
        records = await paged(api, path, {'contract': req.symbol})
    data = []
    for item in records:
        read.scoped(item, req.symbol)
        if str(item.get('settle', 'USDT')).upper() != 'USDT':
            raise ValueError('Wrong Gate delivery settlement')
        if isinstance(req, m.GetPositionHistory):
            if item.get('side') not in ('long', 'short'):
                raise ValueError('Unexpected Gate delivery close side')
            number(decimal_string(item.get('pnl')).removeprefix('-'))
        if isinstance(req, m.GetFillHistory):
            order_id(str(item.get('order_id')))
            positive(decimal_string(item.get('price')))
            positive(decimal_string(item.get('size')).removeprefix('-'))
        if start <= stamp(item, key) < end:
            data.append(fields(item, columns))
    return info | {
        'source': DELIVERY + path,
        'settle': 'USDT',
        'kind': req.kind,
        'startMs': start,
        'endMs': end,
        'count': len(data),
        'data': sorted(data, key=lambda x: stamp(x, key), reverse=True),
    }
