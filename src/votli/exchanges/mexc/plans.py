"""Keep trigger order references isolated from linked TP/SL order IDs."""

from asyncio import sleep
from time import time_ns
from typing import TYPE_CHECKING

from votli.core.rest import fields, rows
from votli.products.receipts import order_id


if TYPE_CHECKING:
    from votli.core.values import Row
    from votli.exchanges.mexc.client import Client

TRIGGER_FIELDS = (
    'id symbol vol side openType positionMode triggerPrice price triggerType state orderType '
    'leverage executeCycle trend errorCode orderId createTime updateTime reduceOnly priceProtect '
    'stopLossPrice takeProfitPrice lossTrend profitTrend'
)


async def query(
    api: Client, symbol: str, *, algo_id: str | None = None, limit: int = 100, pending: bool = False
) -> Row:
    end = time_ns() // 1_000_000
    start = end - 7 * 86_400_000 + 1
    params: Row = {'symbol': symbol, 'start_time': start, 'end_time': end, 'page_size': limit}
    if pending:
        params['states'] = '1'
    seen: dict[str, Row] = {}
    for page in range(1, 101):
        if page > 1:
            await sleep(0.11)
        data = rows(await api.read('planorder/list/orders', **params, page_num=page))
        if len(data) > limit:
            raise ValueError('Oversized MEXC trigger page')
        for item in data:
            key = order_id(str(item.get('id')))
            state = item.get('state')
            if (
                item.get('symbol') != symbol
                or key in seen
                or type(state) is not int
                or state not in range(1, 6)
                or (pending and state != 1)
            ):
                raise ValueError('Inconsistent MEXC trigger page')
            seen[key] = fields(item, TRIGGER_FIELDS) | {'algoId': key}
        if algo_id is None:
            return {
                'data': list(seen.values()),
                'scope': 'trigger',
                'possiblyTruncated': True,
                'startMs': start,
                'endMs': end + 1,
                'warning': 'Only recent trigger plans from the last seven days. Older orders may be absent.',
            }
        if len(data) < limit:
            if algo_id in seen:
                return {'data': [seen[algo_id]], 'scope': 'trigger'}
            break
    raise ValueError('No unique trigger plan in the last seven days. Status unknown.')


async def cancel(api: Client, symbol: str, algo_id: str, mode: int) -> list[Row]:
    result = await query(api, symbol, algo_id=algo_id, pending=True)
    entry = rows(result['data'])[0]
    if type(entry.get('positionMode')) is not int or entry.get('positionMode') != mode:
        raise ValueError('Unexpected trigger position mode')
    return [{'symbol': symbol, 'orderId': algo_id}]


TRAIL_FIELDS = (
    'id symbol state side positionMode openType vol trend activePrice markPrice '
    'backType backValue triggerPrice orderId errorCode createTime updateTime reduceOnly triggerType'
)


async def trailing(
    api: Client, symbol: str, *, algo_id: str | None = None, pending: bool = False, limit: int = 20
) -> Row:
    # Query each native state separately. Pending includes both waiting and activated orders.
    found: dict[str, Row] = {}
    calls = 0
    capped = False
    size = min(20, limit)
    for state in range(2 if pending else 5):
        for page in range(1, 101):
            if calls:
                await sleep(0.11)
            calls += 1
            entries = rows(
                await api.read(
                    'trackorder/list/orders',
                    symbol=symbol,
                    states=state,
                    pageIndex=page,
                    pageSize=size,
                )
            )
            if len(entries) > size:
                raise ValueError('Oversized MEXC trailing page')
            for item in entries:
                key = order_id(str(item.get('id')))
                if (
                    item.get('symbol') != symbol
                    or key in found
                    or type(item.get('state')) is not int
                    or item['state'] != state
                ):
                    raise ValueError('Mismatched or repeated MEXC trailing entry')
                found[key] = fields(item, TRAIL_FIELDS) | {'algoId': key}
            if len(entries) < size:
                break
            if not algo_id and len(found) >= limit:
                capped = True
                break
        else:
            raise ValueError('Excessive MEXC trailing pages')
    if algo_id is None:
        return {
            'scope': 'trailing',
            'data': list(found.values())[:limit],
            'possiblyTruncated': capped or len(found) > limit,
        }
    if algo_id not in found:
        raise ValueError('MEXC trailing order not found. Status unknown.')
    return {'scope': 'trailing', 'data': [found[algo_id]]}
