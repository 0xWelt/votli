"""Native classic futures reads, scoped to one native symbol."""

import time
from asyncio import sleep
from typing import TYPE_CHECKING

from votli.core import models as m
from votli.core.rest import Call, fields, identifier, one, recent_limit, row, rows, text
from votli.core.values import number
from votli.exchanges.bitget.client import Client, currency, get
from votli.products import order_history
from votli.products.derivatives import models as dm
from votli.products.derivatives.positions import bounds
from votli.products.history import fill_window, history_records


if TYPE_CHECKING:
    from votli.core.values import Row


ORDER = (
    'symbol orderId clientOid orderType size price priceAvg baseVolume side tradeSide posSide '
    'state status posMode marginMode marginCoin force reduceOnly presetStopSurplusPrice '
    'presetStopSurplusExecutePrice presetStopLossExecutePrice '
    'presetStopLossPrice planStatus planType rangeRate callbackRatio triggerPrice triggerType executePrice executeOrderId cTime uTime'
)
POSITION = (
    'symbol posMode marginMode marginCoin marginSize holdSide total available locked leverage '
    'openPriceAvg markPrice liquidationPrice unrealizedPL achievedProfits'
)
FILL = 'symbol tradeId orderId price baseVolume quoteVolume side profit tradeSide posSide cTime'
CLOSED = 'symbol positionId holdSide openAvgPrice closeAvgPrice openTotalPos closeTotalPos pnl netProfit totalFunding openFee closeFee ctime utime'
BILL = 'symbol billId amount fee businessType coin balance cTime'


async def permissions(api: Client, *, spot: bool = False) -> Row:
    data = row(await get(Call('/api/v2/spot/account/info'), api))
    flags = data.get('authorities')
    if not isinstance(flags, list) or not all(isinstance(flag, str) for flag in flags):
        raise ValueError('Missing key authorities')
    if spot:
        return {'canTrade': 'stow' in flags, 'canReadOrders': 'stor' in flags or 'stow' in flags}
    trade = 'coow' in flags
    return {
        'authenticated': True,
        'canTrade': trade,
        'perm': 'trade' if trade else 'read_only' if 'coor' in flags else 'unknown',
        'positionRead': bool({'cpow', 'cpor'}.intersection(flags)),
    }


def scoped(data: object, symbol: str) -> list[Row]:
    items = rows(data)
    if any(
        text(item.get('symbol')).upper() != symbol
        or text(item.get('marginCoin', currency(symbol))).upper() != currency(symbol)
        for item in items
    ):
        raise ValueError('Bitget symbol mismatch')
    return items


async def config(api: Client, symbol: str) -> Row:
    item = row(await api.get('account/account', symbol=symbol, marginCoin=api.settle))
    if (
        item.get('marginCoin') != api.settle
        or item.get('symbol', symbol) != symbol
        or api.settle != currency(symbol)
        or str(item.get('productType', api.settle + '-FUTURES')).upper() != api.settle + '-FUTURES'
    ):
        raise ValueError('Wrong Bitget account scope')
    return item


async def positions(api: Client, symbol: str) -> list[Row]:
    return scoped(
        await api.get('position/single-position', symbol=symbol, marginCoin=api.settle), symbol
    )


async def detail(
    api: Client,
    symbol: str,
    *,
    algo: bool,
    order_id: str | None,
    client_id: str | None = None,
    active_only: bool = False,
    trigger: bool = False,
) -> Row:
    key = 'orderId' if order_id else 'clientOid'
    value = order_id or client_id
    params = {'symbol': symbol, key: value}
    if algo:
        params['planType'] = 'normal_plan' if trigger else 'profit_loss'
        data = row(await api.get('order/orders-plan-pending', **params))
        found = scoped(data.get('entrustedList'), symbol)
        if not found and not active_only:
            data = row(await api.get('order/orders-plan-history', **params))
            found = scoped(data.get('entrustedList'), symbol)
        item = one(found)
        if (item.get('planType') == 'normal_plan') != trigger:
            raise ValueError('Mismatched Bitget plan type')
    else:
        item = one(scoped([await api.get('order/detail', **params)], symbol))
    if (
        item.get(key) != value
        or not item.get('orderId')
        or not item.get('planStatus' if algo else 'state')
    ):
        raise ValueError('Mismatched Bitget order reference')
    return item


async def pending(
    api: Client, symbol: str, limit: int, *, algo: bool, trigger: bool = False
) -> tuple[list[Row], bool]:
    params: Row = {'symbol': symbol, 'limit': limit}
    if algo:
        params['planType'] = 'normal_plan' if trigger else 'profit_loss'
    data = row(
        await api.get('order/orders-plan-pending' if algo else 'order/orders-pending', **params)
    )
    entries = scoped(data.get('entrustedList'), symbol)
    if trigger and any(i.get('planType') != 'normal_plan' for i in entries):
        raise ValueError('Mismatched Bitget plan type')
    return [fields(i, ORDER) for i in entries], len(entries) >= limit


def fill(item: Row) -> Row:
    result = fields(item, FILL)
    if item.get('feeDetail') is not None:
        result['feeDetail'] = [
            fields(i, 'feeCoin totalFee deduction') for i in rows(item['feeDetail'])
        ]
    return result


async def completed_orders(api: Client, req: m.GetOrderHistory) -> Row:
    window = order_history.selected(req)
    params: Row = {
        'symbol': req.symbol,
        'startTime': window[0],
        'endTime': window[1] - 1,
        'limit': 100,
    }
    data: dict[str, Row] = {}
    for _ in range(256):
        page = row(await api.get('order/orders-history', **params))
        items = scoped(page.get('entrustedList'), req.symbol)
        if len(items) > 100:
            raise ValueError('Oversized Bitget order history')
        for item in items:
            key = identifier(text(item.get('orderId')))
            status = text(item.get('status'))
            size = number(item.get('size'))
            filled = number(item.get('baseVolume'))
            if (
                key in data
                or status not in ('filled', 'canceled')
                or item.get('side') not in ('sell', 'buy')
                or str(item.get('productType', api.settle + '-FUTURES')).upper()
                != api.settle + '-FUTURES'
                or filled > size
            ):
                raise ValueError('Unexpected Bitget order history')
            data[key] = fields(item, ORDER + ' orderSource') | {'ordId': key, 'state': status}
        if len(items) < 100:
            return order_history.report(
                req.symbol,
                list(data.values()),
                window,
                source='/api/v2/mix/order/orders-history',
                scope='filled,canceled',
                warning='Check open orders and plans separately. Canceled orders may have fills.',
            ) | {'windowField': 'cTime'}
        cursor = identifier(text(page.get('endId')))
        if cursor != items[-1]['orderId']:
            raise ValueError('Inconsistent Bitget history cursor')
        params['idLessThan'] = cursor
        await sleep(0.1)
    raise ValueError('Incomplete Bitget order history')


async def history(api: Client, req: m.Archive) -> Row:
    if isinstance(req, m.GetOrderHistory):
        return await completed_orders(api, req)
    start, end = bounds(req, time.time_ns() // 1_000_000)
    params: Row = {'limit': 100, 'startTime': start, 'endTime': end}
    if isinstance(req, m.GetBills):
        path, group = 'account/bill', 'bills'
        params['coin'] = api.settle
    else:
        params['symbol'] = req.symbol
        path, group = (
            ('position/history-position', 'list')
            if isinstance(req, dm.GetPositionHistory)
            else ('order/fill-history', 'fillList')
        )
    result: list[Row] = []
    cursors: set[str] = set()
    for _ in range(100):
        data = row(await api.get(path, **params))
        if isinstance(req, m.GetBills):
            entries = rows(data.get(group))
            result.extend(
                fields(i, BILL)
                for i in entries
                if str(i.get('coin')).upper() == api.settle
                and str(i.get('symbol')).upper() == req.symbol
            )
        else:
            entries = scoped(data.get(group), req.symbol)
            if any(
                str(i.get('productType', api.settle + '-FUTURES')).upper()
                != api.settle + '-FUTURES'
                for i in entries
            ):
                raise ValueError('Bitget history product mismatch')
            result.extend(fill(i) if group == 'fillList' else fields(i, CLOSED) for i in entries)
        if len(entries) < 100:
            identity = {'fillList': 'tradeId', 'list': 'positionId', 'bills': 'billId'}[group]
            if isinstance(req, m.GetFillHistory) and (window := req.window()):
                return fill_window(result, 'tradeId', path, window, 'cTime')
            return {'windowDays': 7} | history_records(result, identity, path, start, end)
        cursor = identifier(text(data.get('endId')))
        if cursor in cursors:
            raise ValueError('Repeated Bitget cursor')
        cursors.add(cursor)
        params['idLessThan'] = cursor
    raise ValueError('Bitget history page limit reached')


async def query(api: Client, req: dm.ReadRequest) -> Row:
    if isinstance(req, m.GetBalance):
        data = rows(await api.get('account/accounts'))
        return {
            'data': [
                fields(i, 'marginCoin locked available accountEquity unrealizedPL')
                for i in data
                if i.get('marginCoin') == api.settle
            ]
        }
    if isinstance(req, m.GetTicker):
        raise TypeError('Use public ticker')
    if isinstance(req, m.GetPositions):
        return {'data': [fields(i, POSITION) for i in await positions(api, req.symbol)]}
    if isinstance(req, m.Archive):
        return {'settle': api.settle} | await history(api, req)
    if isinstance(req, (m.GetOrder, dm.GetAlgoOrder)):
        if isinstance(req, m.GetOrder):
            record = await detail(
                api, req.symbol, algo=False, order_id=req.order_id, client_id=req.client_id
            )
        else:
            record = await detail(
                api,
                req.symbol,
                algo=True,
                order_id=req.algo_id,
                client_id=req.algo_client_id,
                trigger=req.trigger,
            )
        return {'data': [fields(record, ORDER)]}
    limit = recent_limit(req.limit, 100)
    if isinstance(req, m.GetFills):
        entries = scoped(
            row(await api.get('order/fills', symbol=req.symbol, limit=limit)).get('fillList'),
            req.symbol,
        )
        return {'data': [fill(i) for i in entries], 'possiblyTruncated': len(entries) >= limit}
    data, truncated = await pending(
        api,
        req.symbol,
        limit,
        algo=isinstance(req, dm.GetOpenAlgoOrders),
        trigger=isinstance(req, dm.GetOpenAlgoOrders) and req.trigger,
    )
    if isinstance(req, m.GetOpenOrders) and not req.ordinary_only:
        for trigger in (False, True):
            stops, more = await pending(api, req.symbol, limit, algo=True, trigger=trigger)
            data.extend(stops)
            truncated = truncated or more
    return {'data': data, 'possiblyTruncated': truncated}
