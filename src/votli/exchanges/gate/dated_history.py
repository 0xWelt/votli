"""Bound Gate delivery and option histories to a single dated contract."""

from asyncio import sleep
from typing import TYPE_CHECKING

from votli.core import models as m
from votli.core.rest import decimal_string, fields, rows, text
from votli.core.values import epoch_ms, number, positive
from votli.exchanges.gate import read
from votli.exchanges.gate.client import DELIVERY, OPTIONS
from votli.products import order_history
from votli.products.derivatives import models as dm
from votli.products.derivatives import options
from votli.products.receipts import order_id


if TYPE_CHECKING:
    from votli.core.values import Row
    from votli.exchanges.gate.client import Client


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
            raise ValueError('Too many Gate records')
        for item in page:
            key = read.order_id(item)
            if key in result:
                raise ValueError('Duplicate Gate dated record')
            result[key] = item
        if len(page) < LIMIT:
            if offset:
                head = rows(await api.get(path, **params, limit=LIMIT, offset=0))
                if head != list(result.values())[:LIMIT]:
                    raise ValueError('Gate dated list changed during pagination')
            return list(result.values())
    raise ValueError('Gate dated pagination limit exceeded')


def params(api: Client, symbol: str, start: int, end: int) -> Row:
    if api.prefix == OPTIONS:
        return {
            'contract': symbol,
            'underlying': options.series('gate', symbol).family,
            'from': start // 1000,
            'to': (end - 1) // 1000,
        }
    return {'contract': symbol}


def check_series(api: Client, item: Row, symbol: str) -> None:
    if str(item.get('settle', 'USDT')).upper() != 'USDT':
        raise ValueError('Wrong Gate settlement')
    if api.prefix == OPTIONS:
        family = options.series('gate', symbol).family
        if item.get('underlying', family) != family or item.get('contract') != symbol:
            raise ValueError('Wrong Gate option series')


async def orders(api: Client, req: m.GetOrderHistory | dm.GetAlgoOrderHistory) -> Row:
    algo = isinstance(req, dm.GetAlgoOrderHistory)
    path = 'price_orders' if algo else 'orders'
    start, end = order_history.selected(req)
    data = []
    filters = params(api, req.symbol, start, end) | {'status': 'finished'}
    for item in await paged(api, path, filters):
        check_series(api, item, req.symbol)
        if item.get('status') != 'finished':
            raise ValueError('Unexpected Gate dated order')
        record = read.historical_order(
            item,
            req.symbol,
            'trigger' if algo else 'orders',
            'option' if api.prefix == OPTIONS else 'usdt_futures',
        )
        if start <= epoch_ms(record['cTime']) < end:
            data.append(record)
    return order_history.report(
        req.symbol,
        data,
        (start, end),
        source=api.prefix + path,
        scope='finished',
        kind=req.kind,
        warning='Only finished orders for the requested option. Check open orders separately.'
        if api.prefix == OPTIONS
        else 'Finished strategies only. Verify child orders and fills separately.'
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


async def closes(api: Client, symbol: str) -> tuple[list[Row], str, Row]:
    if api.prefix == OPTIONS:
        items = rows(
            await api.get(
                'position_close', contract=symbol, underlying=options.series('gate', symbol).family
            )
        )
        return (
            items,
            'contract time side pnl settle_size',
            {
                'scope': 'position_close',
                'warning': 'The option close endpoint has no cursor. This report covers only the records returned by Gate.',
            },
        )
    records = rows(await api.get('position_close', contract=symbol, limit=LIMIT))
    if len(records) >= LIMIT:
        raise ValueError(
            'Gate delivery close history has no pagination. Cannot verify a full response.'
        )
    return records, read.CLOSED, {}


async def fetch(api: Client, req: m.Archive) -> Row:
    if api.prefix not in (DELIVERY, OPTIONS) or (
        api.prefix == OPTIONS and isinstance(req, (m.GetBills, dm.GetAlgoOrderHistory))
    ):
        raise ValueError('Unsupported Gate dated history')
    if isinstance(req, (m.GetOrderHistory, dm.GetAlgoOrderHistory)):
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
    elif isinstance(req, dm.GetPositionHistory):
        path, key = 'position_close', 'time'
        start, end = req.window() or (start, end)
        records, columns, info = await closes(api, req.symbol)
    else:
        path, key, columns = 'my_trades', 'create_time', read.FILL
        if api.prefix == OPTIONS:
            columns += ' underlying_price'
        records = await paged(api, path, params(api, req.symbol, start, end))
    data = []
    for item in records:
        read.scoped(item, req.symbol)
        check_series(api, item, req.symbol)
        if isinstance(req, dm.GetPositionHistory):
            if item.get('side') not in ('long', 'short'):
                raise ValueError('Unexpected Gate dated close side')
            number(decimal_string(item.get('pnl')).removeprefix('-'))
        if isinstance(req, m.GetFillHistory):
            order_id(str(item.get('order_id')))
            positive(decimal_string(item.get('price')))
            positive(decimal_string(item.get('size')).removeprefix('-'))
        if start <= stamp(item, key) < end:
            data.append(fields(item, columns))
    return info | {
        'source': api.prefix + path,
        'settle': 'USDT',
        'kind': req.kind,
        'startMs': start,
        'endMs': end,
        'count': len(data),
        'data': sorted(data, key=lambda x: stamp(x, key), reverse=True),
    }
