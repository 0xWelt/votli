"""Bybit V5 signed reads. Limit account output to the requested market and fields."""

import time
from asyncio import sleep
from typing import TYPE_CHECKING
from urllib.parse import unquote

from votli.core import models as m
from votli.core.rest import fields, identifier, one, recent_limit, row, rows, text
from votli.core.values import epoch_ms, number, positive
from votli.exchanges.bybit.client import Client, category, records
from votli.products import order_history
from votli.products.derivatives import models as dm
from votli.products.derivatives.positions import bounds
from votli.products.history import fill_window, history_records


if TYPE_CHECKING:
    from collections.abc import AsyncIterator

    from votli.core.values import Row

ORDER = (
    'symbol orderId orderLinkId parentOrderLinkId orderStatus orderType side positionIdx '
    'price placeType orderIv timeInForce qty leavesQty cumExecQty avgPrice reduceOnly triggerPrice triggerDirection triggerBy '
    'stopOrderType takeProfit stopLoss tpTriggerBy slTriggerBy tpslMode tpLimitPrice slLimitPrice tpOrderType slOrderType createdTime updatedTime'
)
FILL = (
    'symbol execId orderId orderLinkId side execType execQty execPrice execFee feeCurrency execTime'
)
BILL = 'id symbol type currency cashFlow change funding fee transactionTime tradeId orderId'
CLOSED = (
    'symbol side orderId avgEntryPrice avgExitPrice closedSize closedPnl createdTime updatedTime'
)
POSITION = 'symbol positionIdx side size avgPrice markPrice liqPrice unrealisedPnl leverage positionStatus isReduceOnly takeProfit stopLoss trailingStop positionIM updatedTime'


async def permissions(api: Client, *, spot: bool = False) -> Row:
    info = await api.get('user/query-api')
    mode = info.get('readOnly')
    if type(mode) is not int or mode not in (0, 1):
        raise ValueError('Missing key permissions')
    flags = row(info.get('permissions'))
    if spot:
        spot_flags = flags.get('Spot')
        if spot_flags is None:
            return {'readOnly': mode == 1, 'canTrade': False if mode else None}
        if not isinstance(spot_flags, list) or not all(isinstance(v, str) for v in spot_flags):
            raise ValueError('Invalid Bybit spot permissions')
        return {'readOnly': mode == 1, 'canTrade': mode == 0 and 'SpotTrade' in spot_flags}
    contract = flags.get('ContractTrade')
    if not isinstance(contract, list) or not all(isinstance(v, str) for v in contract):
        raise ValueError('Missing contract permissions')
    trade = mode == 0 and 'Order' in contract
    return {
        'authenticated': True,
        'canTrade': trade,
        'perm': 'trade' if trade else 'read_only',
        'posMode': 'symbol_specific',
    }


def scoped(result: Row, symbol: str) -> list[Row]:
    items = records(result, category(symbol))
    if any(item.get('symbol') != symbol for item in items):
        raise ValueError('Unexpected symbol')
    return items


async def positions(api: Client, symbol: str) -> list[Row]:
    result = await api.get('position/list', category=category(symbol), symbol=symbol)
    if result.get('nextPageCursor'):
        raise ValueError('Incomplete position response')
    return scoped(result, symbol)


async def detail(
    api: Client, symbol: str, *, algo: bool, order_id: str | None, client_id: str | None = None
) -> Row:
    key = 'orderId' if order_id else 'orderLinkId'
    value = order_id or client_id
    query = {
        'category': category(symbol),
        'symbol': symbol,
        'orderFilter': 'StopOrder' if algo else 'Order',
        key: value,
    }
    result = await api.get('order/realtime', **query)
    matches = scoped(result, symbol)
    if not matches:
        matches = scoped(await api.get('order/history', **query), symbol)
    item = one(matches)
    if item.get(key) != value or not item.get('orderId') or not item.get('orderStatus'):
        raise ValueError('Mismatched Bybit order')
    if (item.get('stopOrderType') not in (None, '', 'UNKNOWN')) != algo:
        raise ValueError('Unexpected Bybit order family')
    return item


def next_cursor(page: Row, seen: set[str]) -> str:
    raw = page.get('nextPageCursor')
    if raw == '':
        return ''
    cursor = unquote(text(raw), errors='strict')
    if cursor in seen:
        raise ValueError('Repeated Bybit cursor')
    seen.add(cursor)
    return cursor


SHORT_STATES = ('Cancelled', 'Rejected', 'Deactivated')
ORDER_WARNING = 'Cancelled, Rejected and Deactivated are limited to the latest 10,000 records in 24 hours. History may lag. Check realtime orders and fills separately.'


async def order_rows(
    api: Client,
    symbol: str,
    series: str,
    family: str,
    window: tuple[int, int],
    *,
    as_of: int | None = None,
) -> AsyncIterator[Row]:
    start, end = window
    # A filtered request for canceled orders drops partly filled orders. Read both scopes.
    for short in (False, True):
        lo = max(start, (as_of or end) - 86_400_000) if short else start
        if lo >= end:
            continue
        params: Row = {
            'category': series,
            'symbol': symbol,
            'orderFilter': family,
            'startTime': lo,
            'endTime': end - 1,
            'limit': 50,
        }
        if short:
            params['orderStatus'] = ','.join(SHORT_STATES)
        seen: set[str] = set()
        count = 0
        for _ in range(256):
            page = await api.get('order/history', **params)
            items = records(page, series)
            if len(items) > 50 or page.get('category') != series:
                raise ValueError('Invalid Bybit history page')
            count += len(items)
            if short and count >= 10_000:
                raise ValueError('Bybit cancellation history may be truncated')
            for item in items:
                status = text(item.get('orderStatus'))
                if (
                    item.get('symbol') != symbol
                    or item.get('category', series) != series
                    or (status in SHORT_STATES) != short
                    or not lo <= epoch_ms(item.get('createdTime')) < end
                    or (item.get('stopOrderType') not in (None, '', 'UNKNOWN'))
                    != (family == 'StopOrder')
                ):
                    raise ValueError('Bybit order outside requested history')
                yield item
            cursor = next_cursor(page, seen)
            if not cursor:
                break
            if not items:
                raise ValueError('Empty Bybit history page with cursor')
            params['cursor'] = cursor
            await sleep(0.1)
        else:
            raise ValueError('Incomplete Bybit order history')


async def orders(api: Client, req: m.GetOrderHistory | dm.GetAlgoOrderHistory, settle: str) -> Row:
    window = order_history.selected(req)
    now = (
        time.time_ns() // 1_000_000
        if isinstance(req, m.GetOrderHistory) and req.window()
        else window[1]
    )
    algo = isinstance(req, dm.GetAlgoOrderHistory)
    family = 'StopOrder' if algo else 'Order'
    data: dict[str, Row] = {}
    async for item in order_rows(api, req.symbol, category(req.symbol), family, window, as_of=now):
        key = identifier(text(item.get('orderId')))
        size = number(item.get('qty'))
        executed = number(item.get('cumExecQty'))
        status = text(item.get('orderStatus'))
        if (
            key in data
            or item.get('settleCoin', settle) != settle
            or item.get('side') not in ('Buy', 'Sell')
            or status
            not in (
                *SHORT_STATES,
                'New',
                'PartiallyFilled',
                'Filled',
                'Untriggered',
                'Triggered',
                'PartiallyFilledCanceled',
                'Created',
                'Active',
            )
            or (size and executed > size)
            or (status == 'New' and executed)
            or (status == 'Filled' and size and executed != size)
            or (status == 'PartiallyFilled' and not 0 < executed < size)
        ):
            raise ValueError('Inconsistent Bybit order history')
        data[key] = fields(
            item, ORDER + (' orderIv' if category(req.symbol) == 'option' else '')
        ) | {
            'algoId' if algo else 'ordId': key,
            'state': status,
            'cTime': item['createdTime'],
            'uTime': item.get('updatedTime'),
        }
    return order_history.report(
        req.symbol,
        list(data.values()),
        window,
        kind=req.kind,
        source='/v5/order/history',
        scope=family,
        warning=ORDER_WARNING,
    ) | {'windowField': 'createdTime'}


async def closed_options(api: Client, req: dm.GetPositionHistory) -> Row:
    start, end = bounds(req, time.time_ns() // 1_000_000)
    if end - start >= 7 * 86_400_000:
        raise ValueError('Bybit option position windows cannot exceed seven days')
    params: Row = {
        'category': 'option',
        'symbol': req.symbol,
        'startTime': start,
        'endTime': end,
        'limit': 100,
    }
    data: list[Row] = []
    seen: set[str] = set()
    identities: set[tuple[object, ...]] = set()
    path = 'position/get-closed-positions'
    for _ in range(100):
        page = await api.get(path, **params)
        items = scoped(page, req.symbol)
        if len(items) > 100 or page.get('category') != 'option':
            raise ValueError('Invalid closed options page')
        for item in items:
            opened = epoch_ms(item.get('openTime'))
            closed = epoch_ms(item.get('closeTime'))
            qty = positive(item.get('qty'))
            side = text(item.get('side'))
            if (
                not start <= closed <= end
                or opened > closed
                or side not in ('Buy', 'Sell')
                or item.get('settleCoin', 'USDT') != 'USDT'
            ):
                raise ValueError('Unexpected Bybit option position')
            for key in ('totalOpenFee', 'totalCloseFee', 'deliveryFee', 'totalPnl'):
                number(text(item.get(key)).removeprefix('-'))
            identity = (opened, closed, side, qty)
            if identity in identities:
                raise ValueError('Indistinguishable Bybit option closes')
            identities.add(identity)
            data.append(
                fields(
                    item,
                    'symbol side totalOpenFee totalCloseFee deliveryFee qty openTime closeTime avgExitPrice deliveryPrice avgEntryPrice totalPnl',
                )
            )
        cursor = next_cursor(page, seen)
        if not cursor:
            return {
                'kind': req.kind,
                'source': '/v5/' + path,
                'startMs': start,
                'endMs': end + 1,
                'count': len(data),
                'data': data,
                'warning': 'Bybit retains closed options positions for up to six months.',
            }
        if not items:
            raise ValueError('Empty option close page with cursor')
        params['cursor'] = cursor
        await sleep(0.1)
    raise ValueError('Unverified Bybit option close pagination')


def check_option_page(page: Row, items: list[Row], start: int, end: int, *, bill: bool) -> None:
    raw = records(page, 'option')
    if not bill and page.get('category') != 'option':
        raise ValueError('Unverified Bybit option history category')
    if len(raw) > (50 if bill else 100) or (not raw and page.get('nextPageCursor')):
        raise ValueError('Invalid Bybit option history page')
    for entry in items:
        identifier(text(entry.get('id' if bill else 'execId')))
        if not start <= epoch_ms(entry.get('transactionTime' if bill else 'execTime')) <= end:
            raise ValueError('Bybit option record outside selected window')


async def history(api: Client, req: m.Archive, settle: str) -> Row:
    if isinstance(req, (m.GetOrderHistory, dm.GetAlgoOrderHistory)):
        return await orders(api, req, settle)
    product = category(req.symbol)
    if product == 'option' and isinstance(req, dm.GetPositionHistory):
        return await closed_options(api, req)
    query: Row = {'category': product, 'symbol': req.symbol, 'limit': 100}
    if isinstance(req, m.GetBills):
        path, keys = 'account/transaction-log', BILL
        query = {'accountType': 'UNIFIED', 'category': product, 'currency': settle, 'limit': 50}
    elif isinstance(req, dm.GetPositionHistory):
        path, keys = 'position/closed-pnl', CLOSED
    else:
        path, keys = 'execution/list', FILL
    start, end = bounds(req, time.time_ns() // 1_000_000)
    query.update(startTime=start, endTime=end)
    seen: set[str] = set()
    data: list[Row] = []
    for _ in range(100):
        page = await api.get(path, **query)
        if isinstance(req, m.GetBills):
            items = [
                i
                for i in records(page, product)
                if i.get('symbol') == req.symbol
                and i.get('currency') == settle
                and i.get('category') == product
            ]
        else:
            items = scoped(page, req.symbol)
            if any(
                i.get('settleCoin', settle) != settle or i.get('category', product) != product
                for i in items
            ):
                raise ValueError('Bybit history product mismatch')
        if product == 'option':
            check_option_page(page, items, start, end, bill=isinstance(req, m.GetBills))
        data.extend(fields(i, keys) for i in items)
        cursor = next_cursor(page, seen)
        if not cursor:
            identity = 'id' if keys == BILL else 'execId' if keys == FILL else 'orderId'
            if isinstance(req, m.GetFillHistory) and (window := req.window()):
                return fill_window(data, 'execId', path, window, 'execTime')
            return {'windowDays': 7} | history_records(data, identity, path, start, end)
        query['cursor'] = cursor
    raise ValueError('Bybit history page limit reached')


async def query(api: Client, req: dm.ReadRequest, *, settle: str = 'USDT') -> Row:
    if isinstance(req, m.GetBalance):
        account = one(
            records(await api.get('account/wallet-balance', accountType='UNIFIED', coin=settle))
        )
        if account.get('accountType') != 'UNIFIED':
            raise ValueError('Unexpected account type')
        return {
            'data': [
                fields(i, 'coin equity walletBalance unrealisedPnl locked')
                for i in rows(account.get('coin'))
                if i.get('coin') == settle
            ]
        }
    if isinstance(req, m.GetTicker):
        raise TypeError('Use public ticker')
    if isinstance(req, m.GetPositions):
        return {'data': [fields(i, POSITION) for i in await positions(api, req.symbol)]}
    if isinstance(req, m.Archive):
        return {'settle': settle} | await history(api, req, settle)
    if isinstance(req, m.GetOrder):
        item = await detail(
            api, req.symbol, algo=False, order_id=req.order_id, client_id=req.client_id
        )
        return {'data': [fields(item, ORDER)]}
    if isinstance(req, dm.GetAlgoOrder):
        item = await detail(
            api, req.symbol, algo=True, order_id=req.algo_id, client_id=req.algo_client_id
        )
        return {'data': [fields(item, ORDER)]}
    if isinstance(req, m.GetFills):
        page = await api.get(
            'execution/list',
            symbol=req.symbol,
            category=category(req.symbol),
            limit=recent_limit(req.limit, 100),
        )
        keys = FILL
    else:
        params: Row = {
            'category': category(req.symbol),
            'symbol': req.symbol,
            'limit': recent_limit(req.limit, 50),
            'openOnly': 0,
        }
        if isinstance(req, dm.GetOpenAlgoOrders):
            params['orderFilter'] = 'StopOrder'
        elif req.ordinary_only:
            params['orderFilter'] = 'Order'
        page = await api.get('order/realtime', **params)
        keys = ORDER
    data = [fields(i, keys) for i in scoped(page, req.symbol)]
    return {
        'data': data,
        'possiblyTruncated': bool(page.get('nextPageCursor')) or len(data) >= req.limit,
    }
