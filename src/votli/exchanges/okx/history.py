"""Read scoped OKX archives, using the cursor documented for each endpoint."""

import re
from asyncio import sleep
from typing import TYPE_CHECKING

from votli.exchanges.okx import client as okx
from votli.exchanges.okx import order_history, queries
from votli.exchanges.okx.order import instrument_type
from votli.products.history import fill_window


if TYPE_CHECKING:
    from votli.core.values import Row


STREAMS = {
    'fills': (
        okx.FILL_HISTORY,
        'billId',
        'billId ordId tradeId side posSide fillPx fillSz fillPnl fee feeCcy fillTime ts subType',
    ),
    'bills': (
        okx.BILLS,
        'billId',
        'billId ordId tradeId type subType sz px pnl fee balChg ccy ts posBalChg posBal mgnMode',
    ),
    'positions': (
        okx.CYCLES,
        'uTime',
        'cTime uTime direction posSide mgnMode openAvgPx closeAvgPx openMaxPos closeTotalPos pnl realizedPnl fee fundingFee type lever',
    ),
}


async def fetch(
    symbol: str, kind: str, auth: okx.Auth, *, window: tuple[int, int] | None = None
) -> Row:
    if kind == 'algo_orders':
        return await order_history.strategies(symbol, auth)
    if kind == 'orders':
        return await order_history.orders(symbol, auth, window)
    path, key, fields = STREAMS[kind]
    data: list[Row] = []
    params = {'instType': instrument_type(symbol), 'limit': '100'}
    positions = window if kind == 'positions' else None
    fills = window if kind == 'fills' else None
    if positions:
        params['after'] = str(positions[1])
    if fills:
        params.update(begin=str(fills[0]), end=str(fills[1] - 1))
    seen: set[str] = set()
    while True:
        page = await queries.scoped(path, symbol, auth, **params)
        for row in page:
            cursor = row.get(key)
            if not isinstance(cursor, str) or not re.fullmatch('[0-9]{1,32}', cursor):
                raise ValueError('历史记录缺少有效分页标识')
            if (key == 'billId' and cursor in seen) or (
                'after' in params and int(cursor) >= int(params['after'])
            ):
                raise ValueError('历史分页重复或未前进')
            if positions and int(cursor) < positions[0]:
                break
            seen.add(cursor)
            data.append(queries.pick(row, fields))
        if len(page) < 100 or (positions and int(str(page[-1][key])) < positions[0]):
            break
        params['after'] = str(page[-1][key])
        await sleep(0.55)
    result: Row = {
        'action': 'history',
        'instId': symbol,
        'kind': kind,
        'count': len(data),
        'data': data,
    }
    if kind == 'positions':
        result.update(source=path, windowMonths=3)
    if fills:
        result.update(fill_window(data, 'billId', path, fills, 'ts'))
    return result
