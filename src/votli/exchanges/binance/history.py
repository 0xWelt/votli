"""Read bounded inclusive intervals. Never infer positions or ledger entries."""

import time
from asyncio import sleep
from typing import TYPE_CHECKING

from votli.core import models as m
from votli.core.errors import UnsupportedError
from votli.core.values import number
from votli.exchanges.binance import client as api
from votli.exchanges.binance import fields
from votli.products import order_history


if TYPE_CHECKING:
    from votli.core.values import Row
    from votli.exchanges.binance.client import BinanceAuth

DAY = 86_400_000
PAGE = 1000
# Avoid the moving three-month retention boundary for fills and income.
LOOKBACK = 89 * DAY
MAX_PAGES = 256

type Records = dict[tuple[str, str], Row]


def historical_order(raw: Row) -> Row:
    row = fields.order(raw)
    qty = number(row['sz'])
    filled = number(row['accFillSz'])
    if (
        (row['state'] == 'filled' and filled != qty)
        or (row['state'] == 'partially_filled' and not 0 < filled < qty)
        or (row['state'] == 'live' and filled)
    ):
        raise ValueError('Binance 委托状态与成交量不符')
    return row | {'nativeState': raw['status'], 'cTime': str(fields.milliseconds(raw.get('time')))}


def historical_strategy(raw: Row, product: str) -> Row:
    row = fields.order(raw, strategy=True)
    created = fields.milliseconds(raw.get('createTime'))
    stamp = raw.get('triggerTime')
    if stamp not in (None, '', '0') and not (type(stamp) is int and stamp == 0):
        triggered = fields.milliseconds(stamp)
        if triggered < created:
            raise ValueError('Binance 触发时间早于策略创建')
        row['triggerTime'] = str(triggered)
    actual = row.get('actualOrdId')
    row.update(
        cTime=str(created),
        nativeState=raw['algoStatus'],
        orderLookups=order_history.lookups(
            'binance', str(raw['symbol']), [str(actual)] if actual else [], product=product
        ),
    )
    return row


def indexed(rows: list[Row], kind: str, start: int, end: int, product: str) -> Records:
    items: Records = {}
    for raw in rows:
        if kind == 'algo_orders':
            row = historical_strategy(raw, product)
            key = ('algo_orders', str(row['algoId']))
        elif kind == 'orders':
            row = historical_order(raw)
            key = ('orders', str(row['ordId']))
        elif kind == 'fills':
            row = fields.execution(raw)
            key = ('fill', str(row['tradeId']))
        else:
            row = fields.income(raw)
            key = (str(row['type']), str(row['billId']))
        stamp = row['cTime'] if kind in ('orders', 'algo_orders') else row['ts']
        if key in items or not start <= int(str(stamp)) <= end:
            raise ValueError('Binance 记录重复或时间越界')
        items[key] = row
    return items


def combine(left: Records, right: Records) -> Records:
    if left.keys() & right.keys():
        raise ValueError('Binance 跨区间标识重复')
    return left | right


async def fetch(auth: BinanceAuth, req: m.Archive, *, product: str, settle: str) -> Row:
    symbol, kind = req.symbol, req.kind
    inverse = product in ('coin_perpetual', 'coin_futures')
    endpoints = {
        'orders': api.CM_ORDERS if inverse else api.ORDERS,
        'algo_orders': api.CM_ALGO_HISTORY if inverse else api.ALGO_HISTORY,
        'fills': api.CM_FILLS if inverse else api.FILLS,
        'bills': api.CM_INCOME if inverse else api.INCOME,
    }
    if kind not in endpoints:
        raise UnsupportedError('Binance 没有等价历史仓位接口，不根据成交重建')
    calls = 0
    endpoint = endpoints[kind]
    limit = min(PAGE, 100) if endpoint == api.CM_ORDERS else PAGE
    quote = 'USD' if inverse else settle

    async def window(lo: int, hi: int) -> Records:
        nonlocal calls
        if calls >= MAX_PAGES:
            raise ValueError('Binance 历史分页超过安全上限，未导出')
        if calls:
            await sleep(1 if kind == 'bills' else 0.25)
        calls += 1
        raw = api.rows(
            (await api.get(endpoint, auth, symbol=symbol, start_time=lo, end_time=hi, limit=limit)),
            symbol,
        )
        # Commission currency may differ from contract settlement.
        if any(
            i.get('marginAsset', settle) != settle
            or i.get('quoteAsset', quote) != quote
            or i.get('pair', symbol.partition('_')[0]) != symbol.partition('_')[0]
            for i in raw
        ):
            raise ValueError('Binance history contract mismatch')
        seen = indexed(raw, kind, lo, hi, product)
        if len(seen) < limit:
            return seen
        if len(seen) > limit or hi == lo:
            raise ValueError('Binance 历史单毫秒已满或接口超限，无法确认完整性')
        mid = (lo + hi) // 2
        full = combine((await window(lo, mid)), (await window(mid + 1, hi)))
        if any(full.get(key) != row for key, row in seen.items()):
            raise ValueError('Binance 历史分页丢失或数据已变化')
        return full

    if kind in ('orders', 'algo_orders'):
        start, end = order_history.selected(req)
        orders = await window(start, end - 1)
        return order_history.report(
            symbol,
            list(orders.values()),
            (start, end),
            source=endpoint.path,
            scope='active_and_closed',
            kind=kind,
            warning='仅所选区间创建的活动或已结束委托。创建超过三天且无成交的撤销或过期委托可能缺失。'
            + ('触发不代表成交，须另查子单和成交记录。' if kind == 'algo_orders' else ''),
        )

    end = time.time_ns() // 1_000_000
    start = end - LOOKBACK + 1
    if isinstance(req, m.GetFillHistory) and (interval := req.window()):
        start, end = interval[0], interval[1] - 1
    records: Records = {}
    width = 7 * DAY if kind == 'fills' else LOOKBACK
    for lo in range(start, end + 1, width):
        records = combine(records, (await window(lo, min(lo + width - 1, end))))
    data = sorted(records.values(), key=lambda row: str(row['ts']), reverse=True)
    return {
        'kind': kind,
        'startMs': start,
        'endMs': end + 1 if kind == 'fills' else end,
        'count': len(data),
        'data': data,
        'warning': '仅所选合约的原生记录。交易所留存和入账延时可能影响结果。',
    }
