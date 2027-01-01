"""Resolve a TP/SL plan ID independently of its parent and generated orders."""

from asyncio import sleep
from typing import TYPE_CHECKING

from votli.core.rest import decimal_string, fields, one, rows
from votli.core.values import number, positive
from votli.products.derivatives import models as dm
from votli.products.receipts import Ack, order_id


if TYPE_CHECKING:
    from votli.core.values import Row
    from votli.exchanges.mexc.client import Client
    from votli.products.derivatives.orders import Leg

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
    for name in (
        'volType',
        'positionType',
        'takeProfitReverse',
        'stopLossReverse',
        'takeProfitType',
        'stopLossType',
        'isFinished',
    ):
        if name in item and type(item[name]) is not int:
            raise ValueError('Invalid MEXC stop flag')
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


async def scan(api: Client, symbol: str, *, pending: bool) -> dict[str, Row]:
    filters: Row = {'is_finished': 0, 'state': 1} if pending else {}
    seen: dict[str, Row] = {}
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
            seen[key] = entry
        if len(items) < PAGE:
            return seen
    raise ValueError('Incomplete MEXC TP/SL listing')


async def detail(api: Client, symbol: str, algo_id: str, *, pending: bool = False) -> Row:
    plans = await scan(api, symbol, pending=pending)
    if algo_id not in plans:
        raise ValueError('No matching MEXC TP/SL plan in the scanned pages. Status unknown.')
    return plans[algo_id]


def prices(req: dm.PlaceAlgoOrder, leg: Leg) -> Row:
    params: Row = {}
    if leg.tp:
        params.update(takeProfitPrice=leg.tp, profitTrend=2 if req.tp_type == 'mark' else 1)
    if leg.sl:
        params.update(stopLossPrice=leg.sl, lossTrend=2 if req.sl_type == 'mark' else 1)
    if isinstance(req, dm.AmendAlgoOrder):
        return params | {'stopPlanOrderId': int(req.algo_id)}
    params.update(
        vol=leg.quantity,
        volType=1,
        profitLossVolType='SAME',
        takeProfitReverse=2,
        stopLossReverse=2,
        takeProfitType=int(req.tp_limit is not None),
        stopLossType=int(req.sl_limit is not None),
    )
    params.setdefault('lossTrend', 1)
    params.setdefault('profitTrend', 1)
    if req.tp_limit:
        params['takeProfitOrderPrice'] = req.tp_limit
    if req.sl_limit:
        params['stopLossOrderPrice'] = req.sl_limit
    return params


def check_amend(req: dm.AmendAlgoOrder, plan: Row) -> None:
    selected = 'takeProfit' if req.tp else 'stopLoss'
    other = 'stopLoss' if req.tp else 'takeProfit'
    unused = plan.get(other + 'Price')
    if (
        str(plan.get('orderId')) != '0'
        or plan.get('volType') != 1
        or plan.get('profitLossVolType') != 'SAME'
        or plan.get(selected + 'Reverse') != 2
        or plan.get(selected + 'Type') != 0
        or (unused not in (None, '') and number(decimal_string(unused)))
        or positive(decimal_string(plan.get('vol'))) != positive(req.quantity)
    ):
        raise ValueError('Expected one fixed-size, non-reversing market stop of unchanged size')
    positive(decimal_string(plan.get(selected + 'Price')))


async def prepare(api: Client, req: dm.PlaceAlgoOrder, leg: Leg, positions: list[Row]) -> Row:
    side = 1 if req.position_side == 'long' else 2
    mode = 1 if req.margin_mode == 'isolated' else 2
    pos = one([p for p in positions if p.get('positionType') == side and p.get('openType') == mode])
    if any(type(pos.get(key)) is not int for key in ('positionType', 'openType', 'state')):
        raise ValueError('Invalid MEXC position metadata')
    position = order_id(str(pos.get('positionId')))
    available = positive(decimal_string(pos.get('holdVol'))) - number(
        decimal_string(pos.get('frozenVol'))
    )
    if pos.get('state') != 1 or available < positive(req.quantity):
        raise ValueError('Insufficient MEXC position for TP/SL')
    params = prices(req, leg)
    if isinstance(req, dm.AmendAlgoOrder):
        target = await detail(api, req.symbol, req.algo_id, pending=True)
        if str(target.get('positionId')) != position or target.get('positionType') != side:
            raise ValueError('Mismatched MEXC stop position')
        check_amend(req, target)
        return params
    for plan in (await scan(api, req.symbol, pending=True)).values():
        if order_id(str(plan.get('positionId'))) != position:
            continue
        if plan.get('volType') != 1 or plan.get('profitLossVolType') != 'SAME':
            raise ValueError('Cannot verify MEXC reserved protection quantity')
        available -= positive(decimal_string(plan.get('vol')))
    if available < positive(req.quantity):
        raise ValueError('Insufficient MEXC unprotected quantity')
    return params | {'positionId': int(position)}


def placement(raw: object, symbol: str) -> Ack:
    item = one(rows(raw))
    code = item.get('errorCode', 0)
    if item.get('symbol') != symbol or type(code) is not int or code != 0:
        return Ack()
    return Ack('accepted', order_id(str(item.get('id'))), '0')
