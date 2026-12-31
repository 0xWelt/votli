"""Read bounded inclusive intervals. Never infer positions or ledger entries."""

import time
from asyncio import sleep
from typing import TYPE_CHECKING

from votli.cex.binance import client as api
from votli.cex.binance import fields
from votli.cex.runtime import UnsupportedError


if TYPE_CHECKING:
    from votli.cex.common import Row
    from votli.envfile import BinanceAuth

DAY = 86_400_000
PAGE = 1000
# The two endpoints retain three months. Avoid the moving retention boundary.
LOOKBACK = 89 * DAY
MAX_PAGES = 256

type Records = dict[tuple[str, str], Row]


def indexed(rows: list[Row], kind: str, start: int, end: int) -> Records:
    project = fields.execution if kind == 'fills' else fields.income
    items: Records = {}
    for raw in rows:
        row = project(raw)
        key = (
            ('fill', str(row['tradeId']))
            if kind == 'fills'
            else (str(row['type']), str(row['billId']))
        )
        if key in items or not start <= int(str(row['ts'])) <= end:
            raise ValueError('Binance 记录重复或时间越界')
        items[key] = row
    return items


def combine(left: Records, right: Records) -> Records:
    if left.keys() & right.keys():
        raise ValueError('Binance 跨区间标识重复')
    return left | right


async def fetch(auth: BinanceAuth, symbol: str, kind: str) -> Row:
    if kind not in ('fills', 'bills'):
        raise UnsupportedError('Binance 没有等价历史仓位接口，不根据成交重建')
    calls = 0
    endpoint = api.FILLS if kind == 'fills' else api.INCOME

    async def window(lo: int, hi: int) -> Records:
        nonlocal calls
        if calls >= MAX_PAGES:
            raise ValueError('Binance 历史分页超过安全上限，未导出')
        if calls:
            await sleep(1 if kind == 'bills' else 0.25)
        calls += 1
        raw = api.rows(
            (await api.get(endpoint, auth, symbol=symbol, start_time=lo, end_time=hi, limit=PAGE)),
            symbol,
        )
        seen = indexed(raw, kind, lo, hi)
        if len(seen) < PAGE:
            return seen
        if len(seen) > PAGE or hi == lo:
            raise ValueError('Binance 历史单毫秒已满或接口超限，无法确认完整性')
        mid = (lo + hi) // 2
        full = combine((await window(lo, mid)), (await window(mid + 1, hi)))
        if any(full.get(key) != row for key, row in seen.items()):
            raise ValueError('Binance 历史分页丢失或数据已变化')
        return full

    end = time.time_ns() // 1_000_000
    start = end - LOOKBACK + 1
    records: Records = {}
    width = 7 * DAY if kind == 'fills' else LOOKBACK
    for lo in range(start, end + 1, width):
        records = combine(records, (await window(lo, min(lo + width - 1, end))))
    data = sorted(records.values(), key=lambda row: str(row['ts']), reverse=True)
    return {
        'kind': kind,
        'startMs': start,
        'endMs': end,
        'count': len(data),
        'data': data,
        'warning': '仅所选合约的原生记录。区间为最近 89 天，交易所留存和入账延时可能影响结果。',
    }
