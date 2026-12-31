"""Resolve a TP/SL plan ID independently of its parent and generated orders."""

from asyncio import sleep
from typing import TYPE_CHECKING

from votli.cex.rest import fields, rows
from votli.cex.runtime import order_id


if TYPE_CHECKING:
    from votli.cex.common import Row
    from votli.cex.mexc.client import Client

PAGE = 100
PATH = 'stoporder/list/orders'
FIELDS = (
    'id orderId positionId placeOrderId symbol positionType state isFinished triggerSide '
    'vol realityVol volType profitLossVolType takeProfitVol stopLossVol '
    'stopLossPrice takeProfitPrice lossTrend profitTrend priceProtect '
    'takeProfitReverse stopLossReverse takeProfitType takeProfitOrderPrice '
    'stopLossType stopLossOrderPrice errorCode createTime updateTime'
)


def project(item: Row, symbol: str, *, pending: bool) -> Row:
    state = item.get('state')
    if (
        item.get('symbol') != symbol
        or type(state) is not int
        or state not in range(1, 6)
        or (pending and (state != 1 or item.get('isFinished', 0) != 0))
    ):
        raise ValueError('Unexpected MEXC TP/SL record')
    return fields(item, FIELDS) | {'algoId': order_id(str(item.get('id')))}


async def pending_orders(api: Client, symbol: str, limit: int) -> Row:
    items = rows(
        await api.read(PATH, symbol=symbol, is_finished=0, state=1, page_num=1, page_size=limit)
    )
    data = [project(i, symbol, pending=True) for i in items]
    if len(items) > limit or len({i['algoId'] for i in data}) != len(data):
        raise ValueError('Inconsistent MEXC pending TP/SL list')
    return {'scope': 'tp_sl', 'data': data, 'possiblyTruncated': len(data) == limit}


async def detail(api: Client, symbol: str, algo_id: str, *, pending: bool = False) -> Row:
    filters: Row = {'is_finished': 0, 'state': 1} if pending else {}
    seen: set[str] = set()
    match = None
    for page in range(1, 101):
        if page > 1:
            await sleep(0.11)
        items = rows(await api.read(PATH, symbol=symbol, page_num=page, page_size=PAGE, **filters))
        if len(items) > PAGE:
            raise ValueError('Oversized MEXC TP/SL page')
        for item in items:
            entry = project(item, symbol, pending=pending)
            key = str(entry['algoId'])
            if key in seen:
                raise ValueError('Repeated MEXC strategy ID')
            seen.add(key)
            if key == algo_id:
                match = entry
        if len(items) < PAGE:
            if match is not None:
                return match
            break
    raise ValueError('No matching MEXC TP/SL plan in the scanned pages. Status unknown.')
