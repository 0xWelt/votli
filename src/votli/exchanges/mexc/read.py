"""Only allowlisted MEXC fields. A symbol-scoped request never leaks other trades."""

from asyncio import sleep
from time import time_ns
from typing import TYPE_CHECKING

from votli.core import models as m
from votli.core.errors import UnsupportedError
from votli.core.rest import decimal_string, fields, recent_limit, row, rows, text
from votli.core.values import epoch_ms, number
from votli.exchanges.mexc import plans, stops
from votli.exchanges.mexc.client import PRIVATE, Client
from votli.products import order_history
from votli.products.derivatives import models as dm
from votli.products.derivatives.positions import bounds
from votli.products.fees import rates, schedule
from votli.products.receipts import order_id


if TYPE_CHECKING:
    from collections.abc import AsyncIterator

    from votli.core.values import Row


ORDER = 'symbol orderId positionId price vol leverage side category orderType dealAvgPrice dealVol makerFee takerFee feeCurrency openType externalOid state stopLossPrice takeProfitPrice createTime updateTime positionMode reduceOnly'
POSITION = 'positionId symbol positionType openType holdVol frozenVol state holdAvgPrice liquidatePrice im oim leverage realised pnl updateTime'
FILL = (
    'symbol id side vol price fee feeCurrency profit category orderId timestamp positionMode taker'
)


async def permissions(api: Client, *, spot: bool = False) -> Row:
    item = row(await api.get('apiKeyInfo'))
    flags = {flag.strip() for flag in text(item.get('permissions')).split(',')}
    validity = item.get('remainingValidity')
    active = None
    if item.get('status') in ('FROZEN', 'DELETE'):
        active = False
    elif (
        item.get('status') == 'VALID'
        and type(validity) is int
        and (validity >= 0 or validity == -999)
    ):
        active = validity != 0
    if spot:
        return {
            'active': active,
            'canTrade': active and 'SPOT_DEAL_WRITE' in flags,
            'canRead': active and 'SPOT_ACCOUNT_READ' in flags,
            'canReadOrders': active and 'SPOT_DEAL_READ' in flags,
        }
    return {
        'authenticated': True,
        'canTrade': active and 'CONTRACT_DEAL_WRITE' in flags,
        'canTradeSpot': active and 'SPOT_DEAL_WRITE' in flags,
        'canReadOrders': 'CONTRACT_DEAL_READ' in flags,
    }


async def fees(symbol: str, *, spot: bool) -> Row:
    api = Client()
    if spot:
        reply = row(await api.get('tradeFee', symbol=symbol))
        if reply.get('code') != 0:
            raise ValueError('Missing cash fee response')
        data = row(reply.get('data'))
        rate = rates(
            data.get('makerCommission'),
            data.get('takerCommission'),
            rpiMaker=data.get('rpiMakerCommission'),
        )
    else:
        data = row(await api.read('account/tiered_fee_rate/v2', symbol=symbol))
        if data.get('symbol') != symbol:
            raise ValueError('Fee symbol mismatch')
        rate = rates(data.get('realMakerFee'), data.get('realTakerFee'))
    return schedule(symbol, [rate])


async def positions(api: Client, symbol: str) -> list[Row]:
    data = rows(await api.read('position/open_positions', symbol=symbol))
    if any(i.get('symbol') != symbol for i in data):
        raise ValueError('Unexpected MEXC position')
    return data


async def detail(api: Client, symbol: str, oid: str | None, client: str | None = None) -> Row:
    path = 'order/get/' + oid if oid else 'order/external/' + symbol + '/' + text(client)
    item = row(await api.read(path))
    if (
        item.get('symbol') != symbol
        or (oid and order_id(str(item.get('orderId'))) != oid)
        or (client and item.get('externalOid') != client)
    ):
        raise ValueError('MEXC order mismatch')
    return item


async def query(api: Client, req: dm.ReadRequest, *, settle: str = 'USDT') -> Row:
    if isinstance(req, m.GetBalance):
        return {
            'data': [
                fields(
                    i, 'currency availableBalance cashBalance frozenBalance equity unrealized bonus'
                )
                for i in rows(await api.read('account/assets'))
                if i.get('currency') == settle
            ]
        }
    if isinstance(req, m.GetPositions):
        return {'data': [fields(i, POSITION) for i in await positions(api, req.symbol)]}
    if isinstance(req, m.GetOrder):
        return {'data': [fields(await detail(api, req.symbol, req.order_id, req.client_id), ORDER)]}
    if isinstance(req, (dm.GetOpenAlgoOrders, dm.GetAlgoOrder)):
        return await strategies(api, req)
    if isinstance(req, (m.GetFillHistory, dm.GetPositionHistory)):
        return {'settle': settle} | await archive(api, req, settle)
    return await activity(api, req)


async def strategies(api: Client, req: dm.GetOpenAlgoOrders | dm.GetAlgoOrder) -> Row:
    if req.trailing:
        if isinstance(req, dm.GetOpenAlgoOrders):
            return await plans.trailing(
                api, req.symbol, limit=recent_limit(req.limit, 100), pending=True
            )
        return await plans.trailing(api, req.symbol, algo_id=text(req.algo_id))
    if req.trigger:
        if isinstance(req, dm.GetOpenAlgoOrders):
            return await plans.query(
                api, req.symbol, limit=recent_limit(req.limit, 100), pending=True
            )
        return await plans.query(api, req.symbol, algo_id=text(req.algo_id))
    if isinstance(req, dm.GetOpenAlgoOrders):
        return await stops.pending_orders(api, req.symbol, recent_limit(req.limit, 100))
    return {'scope': 'tp_sl', 'data': [await stops.detail(api, req.symbol, text(req.algo_id))]}


HISTORY_PAGE = 1000
POSITION_PAGE = 100
POSITION_PATH = 'position/list/history_positions'
FILL_PATH = 'order/list/order_deals/v3'


def history_page(raw: object, page: int, size: int) -> tuple[list[Row], int | None]:
    # The API describes numbered pages but also documents a plain list response.
    if isinstance(raw, list):
        return rows(raw), None
    data = row(raw)
    entries = rows(data.get('resultList'))
    count, pages = data.get('totalCount'), data.get('totalPage')
    if (
        type(count) is not int
        or count < 0
        or type(pages) is not int
        or type(data.get('currentPage')) is not int
        or data.get('currentPage') != page
        or type(data.get('pageSize')) is not int
        or data.get('pageSize') != size
        or pages != (count + size - 1) // size
        or len(entries) != min(size, count - (page - 1) * size)
    ):
        raise ValueError('Inconsistent MEXC history page')
    return entries, count


def position_record(item: Row) -> Row:
    for key, allowed in (('state', (1, 2, 3)), ('positionType', (1, 2)), ('openType', (1, 2))):
        value = item.get(key)
        if type(value) is not int or value not in allowed:
            raise ValueError('Invalid MEXC position state, direction or margin mode')
    if epoch_ms(item.get('createTime')) > epoch_ms(item.get('updateTime')):
        raise ValueError('Inconsistent MEXC position timestamps')
    for key in ('holdVol', 'closeVol'):
        number(decimal_string(item.get(key)))
    result = fields(
        item,
        POSITION
        + ' createTime closeVol openAvgPrice closeAvgPrice newOpenAvgPrice newCloseAvgPrice',
    )
    for key in ('holdFee', 'realised', 'closeProfitLoss', 'fee', 'totalFee'):
        if key in item:
            value = decimal_string(item[key])
            number(value.removeprefix('-'))
            result[key] = value
    return result


ORDER_PATHS = {
    'orders': 'order/list/history_orders',
    'trigger': 'planorder/list/orders',
    'tp_sl': stops.PATH,
    'trailing': 'trackorder/list/orders',
}


def historical_order(item: Row, family: str, product: str, expected: int | None) -> Row:
    state = item.get('state')
    if type(state) is not int or (
        state != expected if expected is not None else state not in range(1, 6)
    ):
        raise ValueError('Unexpected MEXC order state')
    timestamps = {
        'cTime': item.get('createTime'),
        'uTime': item.get('updateTime'),
        'family': family,
    }
    if family == 'orders':
        size = number(decimal_string(item.get('vol')))
        filled = number(decimal_string(item.get('dealVol')))
        if filled > size or type(item.get('side')) is not int or item['side'] not in range(1, 5):
            raise ValueError('Unexpected MEXC order quantities or side')
        return fields(item, ORDER) | timestamps | {'ordId': order_id(str(item.get('orderId')))}
    if family == 'tp_sl':
        entry = stops.project(item, text(item.get('symbol')), pending=False)
        child = item.get('placeOrderId')
    else:
        entry = fields(
            item, plans.TRIGGER_FIELDS if family == 'trigger' else plans.TRAIL_FIELDS
        ) | {'algoId': order_id(str(item.get('id')))}
        child = item.get('orderId')
    ids = [] if child is None or str(child) in ('', '0') else [order_id(str(child))]
    return (
        entry
        | timestamps
        | {
            'orderLookups': order_history.lookups(
                'mexc', text(item['symbol']), ids, product=product
            )
        }
    )


async def order_archive(
    api: Client, req: m.GetOrderHistory | dm.GetAlgoOrderHistory, settle: str, product: str
) -> Row:
    window = order_history.selected(req)
    families = (
        ('orders',) if isinstance(req, m.GetOrderHistory) else ('trigger', 'tp_sl', 'trailing')
    )
    records: dict[tuple[str, str], Row] = {}
    for family in families:
        for state in range(5) if family == 'trailing' else (None,):
            size = 20 if state is not None else 100
            params: Row = {'symbol': req.symbol, 'start_time': window[0], 'end_time': window[1] - 1}
            if family == 'orders':
                params['states'] = '1,2,3,4,5'
            if state is not None:
                params['states'] = state
            if family != families[0] or state:
                await sleep(0.11)
            async for item in pages(
                api, ORDER_PATHS[family], params, size, track=state is not None
            ):
                if item.get('symbol') != req.symbol or item.get('settleCoin', settle) != settle:
                    raise ValueError('Mismatched MEXC historical order')
                entry = historical_order(item, family, product, state)
                key = (family, str(entry['ordId' if family == 'orders' else 'algoId']))
                if key in records:
                    raise ValueError('Duplicate MEXC historical order')
                records[key] = entry
    return order_history.report(
        req.symbol,
        list(records.values()),
        window,
        source=','.join(PRIVATE + ORDER_PATHS[f] for f in families),
        kind=req.kind,
        scope=','.join(families),
        warning='State codes and order IDs are family specific. Verify generated orders and fills separately.',
    ) | {'settle': settle, 'windowField': 'createTime'}


async def pages(
    api: Client, path: str, params: Row, size: int, *, track: bool = False
) -> AsyncIterator[Row]:
    total = None
    for page in range(1, 257):
        if page > 1:
            await sleep(0.11)
        paging = (
            {'pageIndex': page, 'pageSize': size}
            if track
            else {'page_num': page, 'page_size': size}
        )
        entries, count = history_page(await api.read(path, **params, **paging), page, size)
        if len(entries) > size or (page > 1 and total != count):
            raise ValueError('MEXC history pagination changed')
        total = count
        for entry in entries:
            yield entry
        if len(entries) < size or count == page * size:
            return
    raise ValueError('MEXC history exceeded the page budget')


async def archive(api: Client, req: m.GetFillHistory | dm.GetPositionHistory, settle: str) -> Row:
    start, end = bounds(req, time_ns() // 1_000_000)
    if isinstance(req, dm.GetPositionHistory):
        path, size, reference, stamp = POSITION_PATH, POSITION_PAGE, 'positionId', 'updateTime'
    else:
        path, size, reference, stamp = FILL_PATH, HISTORY_PAGE, 'id', 'timestamp'
    records: dict[str, Row] = {}
    params: Row = {'symbol': req.symbol, 'start_time': start, 'end_time': end}
    async for entry in pages(api, path, params, size):
        key = order_id(str(entry.get(reference)))
        if (
            entry.get('symbol') != req.symbol
            or entry.get('settleCoin', settle) != settle
            or key in records
            or not start <= epoch_ms(entry.get(stamp)) <= end
        ):
            raise ValueError('MEXC record outside request or repeated')
        records[key] = (
            position_record(entry)
            if isinstance(req, dm.GetPositionHistory)
            else fields(entry, FILL)
        )
    return {
        'kind': req.kind,
        'source': PRIVATE + path,
        'windowField': stamp,
        'startMs': start,
        'endMs': end + 1,  # Inclusive native bound to exclusive archive boundary.
        'count': len(records),
        'data': sorted(records.values(), key=lambda x: epoch_ms(x[stamp]), reverse=True),
    }


OPEN_PAGE = 100


async def pending(api: Client, symbol: str) -> list[Row]:
    # The open-orders endpoint is account-wide. Don't mistake a first-page miss for empty.
    seen: set[tuple[str, str]] = set()
    found: list[Row] = []
    for page in range(1, 101):
        if page > 1:
            await sleep(0.11)
        data = rows(await api.read('order/list/open_orders', page_num=page, page_size=OPEN_PAGE))
        if len(data) > OPEN_PAGE:
            raise ValueError('Oversized MEXC account page')
        for item in data:
            key = (text(item.get('symbol')), order_id(str(item.get('orderId'))))
            if key in seen or type(item.get('state')) is not int or item.get('state') not in (1, 2):
                raise ValueError('Unexpected pending MEXC order')
            seen.add(key)
            if key[0] == symbol:
                found.append(fields(item, ORDER))
        if len(data) < OPEN_PAGE:
            return found
    raise ValueError('Incomplete MEXC open order listing')


async def activity(api: Client, req: dm.ReadRequest) -> Row:
    if isinstance(req, m.GetOpenOrders):
        limit = recent_limit(req.limit, 100)
        found = await pending(api, req.symbol)
        return {
            'data': found[:limit],
            'possiblyTruncated': len(found) > limit,
            'warning': 'Ordinary orders only. Check conditional orders separately.',
        }
    if isinstance(req, m.GetFills):
        limit = recent_limit(req.limit, 1000)
        raw = await api.read(FILL_PATH, symbol=req.symbol, page_num=1, page_size=limit)
        trades = rows(row(raw).get('resultList') if isinstance(raw, dict) else raw)
        if any(i.get('symbol') != req.symbol for i in trades) or len(trades) > limit:
            raise ValueError('Unexpected MEXC fills')
        return {
            'data': [fields(i, FILL) for i in trades],
            'possiblyTruncated': len(trades) == limit,
        }
    raise UnsupportedError(req.operation)
