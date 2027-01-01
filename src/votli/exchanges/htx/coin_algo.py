"""HTX Classic has separate pending and terminal lists for each strategy family."""

from asyncio import sleep
from typing import TYPE_CHECKING

from votli.core.rest import decimal_string, fields, one, row, rows, text
from votli.core.values import epoch_ms, positive
from votli.exchanges.htx.client import collateral, envelope
from votli.exchanges.htx.client import family as prefix
from votli.products.derivatives import models as dm
from votli.products.order_history import recent
from votli.products.receipts import order_id


if TYPE_CHECKING:
    from votli.core.values import Row
    from votli.exchanges.htx.client import Client


FIELDS = 'symbol contract_code direction offset order_id_str status created_at update_time order_price_type volume order_price trigger_type trigger_price triggered_price triggered_at source_order_id relation_order_id relation_tpsl_order_id tpsl_order_type active_price callback_rate is_active fail_code canceled_at'
SIZE = 50
MAX_PAGES = 100


def kind(req: dm.GetOpenAlgoOrders | dm.GetAlgoOrder | dm.CancelAlgoOrder) -> str:
    return 'trigger' if req.trigger else 'track' if req.trailing else 'tpsl'


def project(item: Row, symbol: str, family: str, *, closed: bool) -> Row:
    oid = order_id(str(item.get('order_id')))
    if (
        item.get('order_id_str') != oid
        or item.get('contract_code') != symbol
        or item.get('symbol') != collateral(symbol)
    ):
        raise ValueError('Unexpected HTX strategy identity')
    if item.get('direction') not in ('buy', 'sell'):
        raise ValueError('Unexpected strategy direction')
    positive(decimal_string(item.get('volume')))
    if family != 'tpsl' and (
        item.get('offset') not in ('open', 'close') or item.get('tpsl_order_type') is not None
    ):
        raise ValueError('Unexpected strategy family')
    if family == 'track':
        positive(decimal_string(item.get('callback_rate')))
        positive(decimal_string(item.get('active_price')))
    else:
        positive(decimal_string(item.get('trigger_price')))
        if family == 'tpsl' and item.get('tpsl_order_type') not in ('tp', 'sl'):
            raise ValueError('Missing HTX protection leg type')
    state = str(item.get('status'))
    allowed = ('4', '5', '6', '11') if closed else ('1', '2', '3')
    if state not in allowed or (state == '11' and family != 'tpsl'):
        raise ValueError('Unexpected HTX strategy state')
    created = epoch_ms(item.get('created_at'))
    if closed and epoch_ms(item.get('update_time')) < created:
        raise ValueError('Unexpected HTX strategy update time')
    result = fields(item, FIELDS) | {'family': family, 'algoId': oid, 'cTime': created}
    if closed:
        result['uTime'] = item['update_time']
    return result


async def scan(api: Client, symbol: str, family: str, *, days: int = 0) -> list[Row]:
    path = prefix(symbol) + family + ('_hisorders' if days else '_openorders')
    params: Row = {'contract_code': symbol, 'page_size': SIZE}
    if not symbol.endswith('-USD'):
        params['symbol'] = symbol[:-6]
    if days:
        params.update(status='0', create_date=days)
        if family != 'tpsl':
            params['trade_type'] = 0
    result: dict[str, Row] = {}
    total = None
    for page in range(1, MAX_PAGES + 1):
        if page > 1:
            await sleep(0.11)
        raw = await api.request(path, params | {'page_index': page})
        data = row(envelope(*raw, v5=False).get('data'))
        count = data.get('total_size')
        if type(count) is not int or count < 0 or (total is not None and count != total):
            raise ValueError('Inconsistent HTX strategy count')
        total = count
        pages = (total + SIZE - 1) // SIZE
        items = rows(data.get('orders'))
        if (
            data.get('current_page') != page
            or data.get('total_page') not in ((0, 1) if not total else (pages,))
            or len(items) != min(SIZE, total - len(result))
        ):
            raise ValueError('Inconsistent HTX strategy page')
        for item in items:
            record = project(item, symbol, family, closed=bool(days))
            key = text(record['algoId'])
            if key in result:
                raise ValueError('Duplicate HTX strategy ID')
            result[key] = record
        if len(result) == total:
            return list(result.values())
    raise ValueError('Excessive HTX strategy pagination')


async def detail(api: Client, req: dm.GetAlgoOrder | dm.CancelAlgoOrder) -> Row:
    oid = order_id(text(req.algo_id))
    family = kind(req)
    for days in (0,) if isinstance(req, dm.CancelAlgoOrder) else (0, 90):
        data = await scan(api, req.symbol, family, days=days)
        matches = [i for i in data if i['algoId'] == oid]
        if matches:
            return one(matches)
    raise ValueError('HTX strategy not found in selected family and retention window')


async def archive(api: Client, req: dm.GetAlgoOrderHistory) -> Row:
    start, end = recent()
    result = []
    paths = []
    for family in ('tpsl', 'trigger', 'track'):
        # Query an extra day around the rolling calendar boundary and clip locally.
        data = await scan(api, req.symbol, family, days=8)
        paths.append(prefix(req.symbol) + family + '_hisorders')
        result.extend(i for i in data if start <= epoch_ms(i['cTime']) < end)
    return {
        'source': paths,
        'scope': 'terminal',
        'kind': req.kind,
        'startMs': start,
        'endMs': end,
        'count': len(result),
        'data': sorted(result, key=lambda i: epoch_ms(i['cTime']), reverse=True),
        'warning': 'Terminal strategies only. Submission of a child order is not proof of execution.',
    }
