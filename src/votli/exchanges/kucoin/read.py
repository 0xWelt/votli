"""Classic account and order queries. Expose only selected scalar fields."""

import time
from asyncio import sleep
from calendar import monthrange
from datetime import UTC, datetime
from typing import TYPE_CHECKING

from votli.core import models as m
from votli.core.errors import UnsupportedError
from votli.core.rest import decimal_string, fields, identifier, one, recent_limit, row, rows, text
from votli.core.values import epoch_ms, number, positive
from votli.exchanges.kucoin.client import Client
from votli.products import order_history
from votli.products.derivatives import models as dm
from votli.products.derivatives.positions import bounds
from votli.products.fees import rates, schedule
from votli.products.receipts import order_id


if TYPE_CHECKING:
    from votli.core.values import Row

ORDER = 'id symbol type side price size dealSize positionSide marginMode clientOid isActive cancelExist status reduceOnly leverage stop stopPriceType stopPrice triggerStopUpPrice triggerStopDownPrice createdAt updatedAt'
POSITION = 'symbol positionSide currentQty isOpen crossMode avgEntryPrice markPrice unrealisedPnl liquidationPrice leverage realLeverage posMargin currentTimestamp'
FILL = 'symbol tradeId orderId side price size fee feeCurrency feeRate liquidity tradeTime createdAt positionSide'


async def permissions() -> Row:
    data = row(await Client(spot=True).get('/api/v1/user/api-key'))
    flags = text(data.get('permission')).split(',')
    return {
        'authenticated': True,
        'canTrade': 'Futures' in flags,
        'canTradeSpot': 'Spot' in flags,
        'canRead': 'General' in flags,
    }


async def fees(symbol: str, *, spot: bool) -> Row:
    reply = await Client(spot=spot).get(
        '/api/v1/trade-fees', **({'symbols': symbol} if spot else {'symbol': symbol})
    )
    data = one(rows(reply)) if spot else row(reply)
    if data.get('symbol') != symbol:
        raise ValueError('Fee symbol mismatch')
    return schedule(symbol, [rates(data.get('makerFeeRate'), data.get('takerFeeRate'))])


async def max_size(req: dm.GetMaxOrderSize) -> Row:
    item = row(
        await Client().get(
            '/api/v2/getMaxOpenSize', symbol=req.symbol, price=req.price, leverage=req.leverage
        )
    )
    if item.get('symbol') != req.symbol:
        raise ValueError('KuCoin opening size mismatch')
    return {
        'price': req.price,
        'leverage': req.leverage,
        **{
            key: format(number(decimal_string(item.get(key))), 'f')
            for key in ('maxBuyOpenSize', 'maxSellOpenSize')
        },
    }


async def positions(api: Client, symbol: str) -> list[Row]:
    items = rows(await api.get('/api/v2/position', symbol=symbol))
    if any(i.get('symbol') != symbol for i in items):
        raise ValueError('KuCoin position mismatch')
    return items


def verify_kind(item: Row, *, strategy: bool) -> None:
    if strategy:
        if item.get('stop') not in ('up', 'down') or item.get('stopPriceType') not in (
            'TP',
            'MP',
            'IP',
        ):
            raise ValueError('Expected KuCoin stop order')
        positive(decimal_string(item.get('stopPrice')))
    elif (
        item.get('stop') not in ('', None)
        or item.get('stopTriggered', False) is not False
        or (
            item.get('stopPrice') not in (None, '')
            and number(decimal_string(item.get('stopPrice')))
        )
    ):
        raise ValueError('KuCoin stop order is not an ordinary order')


def stop_record(item: Row) -> Row:
    return fields(item, ORDER + ' stopTriggered stopTriggeredTime') | {
        'algoId': order_id(text(item.get('id')))
    }


async def detail(
    api: Client, symbol: str, oid: str | None, client: str | None = None, *, strategy: bool = False
) -> Row:
    reply = (
        await api.get('/api/v1/orders/' + oid)
        if oid
        else await api.get('/api/v1/orders/byClientOid', clientOid=text(client))
    )
    item = row(reply)
    if (
        item.get('symbol') != symbol
        or (oid and item.get('id') != oid)
        or (client and item.get('clientOid') != client)
    ):
        raise ValueError('KuCoin order mismatch')
    verify_kind(item, strategy=strategy)
    return item


def numbered(reply: Row, page: int, size: int, expected: int | None) -> tuple[list[Row], int]:
    items = rows(reply.get('items'))
    count = reply.get('totalNum')
    if type(count) is not int or not 0 <= count <= 10_000:
        raise ValueError('Invalid or excessive KuCoin history count')
    pages = (count + size - 1) // size
    if (
        (expected is not None and count != expected)
        or type(reply.get('currentPage')) is not int
        or reply.get('currentPage') != page
        or type(reply.get('pageSize')) is not int
        or reply.get('pageSize') != size
        or type(reply.get('totalPage')) is not int
        or reply.get('totalPage') not in (pages, max(1, pages))
        or len(items) != min(size, count - (page - 1) * size)
    ):
        raise ValueError('Incomplete or changing KuCoin history')
    return items, count


async def fill_history(api: Client, req: m.GetFillHistory, settle: str) -> Row:
    path = '/api/v1/fills'
    start, end = bounds(req, time.time_ns() // 1_000_000)
    data: list[Row] = []
    seen: set[str] = set()
    size = 50
    total = None
    page = 1
    while total is None or len(data) < total:
        if page > 1:
            await sleep(0.1)
        reply = row(
            await api.get(
                path, symbol=req.symbol, startAt=start, endAt=end, currentPage=page, pageSize=size
            )
        )
        items, total = numbered(reply, page, size, total)
        for item in items:
            trade = identifier(text(item.get('tradeId')))
            identifier(text(item.get('orderId')))
            if (
                trade in seen
                or item.get('symbol') != req.symbol
                or item.get('side') not in ('buy', 'sell')
                or item.get('settleCurrency', settle) != settle
                or not start <= epoch_ms(item.get('createdAt')) <= end
            ):
                raise ValueError('Unexpected KuCoin fill')
            seen.add(trade)
            positive(decimal_string(item.get('price')))
            positive(decimal_string(item.get('size')))
            number(decimal_string(item.get('fee')).removeprefix('-'))
            text(item.get('feeCurrency'))
            data.append(fields(item, FILL + ' settleCurrency tradeType marginMode'))
        page += 1
    return {
        'source': path,
        'kind': req.kind,
        'startMs': start,
        'endMs': end + 1,  # Report the frozen inclusive endAt as an exclusive upper bound.
        'count': total,
        'data': data,
        'warning': 'KuCoin trade history may lag recent fills.',
    }


POSITION_PAGE = 200


def check_retention(req: dm.GetPositionHistory) -> None:
    if window := req.window():
        ms = time.time_ns() // 1_000_000
        now = datetime.fromtimestamp(ms // 1000, UTC)
        # Subtract three calendar months, clipping month-end dates such as May 31.
        year, month = divmod(now.year * 12 + (now.month - 1) - 3, 12)
        first = now.replace(
            year=year, month=month + 1, day=min(now.day, monthrange(year, month + 1)[1])
        )
        if window[0] < int(first.timestamp()) * 1000 + ms % 1000:
            raise ValueError('KuCoin position history retains at most three months')


def closed_position(item: Row, symbol: str, lo: int, hi: int, settle: str) -> Row:
    closed = epoch_ms(item.get('closeTime'))
    if (
        item.get('symbol') != symbol
        or item.get('settleCurrency') != settle
        or not lo <= closed <= hi
        or epoch_ms(item.get('openTime')) > closed
    ):
        raise ValueError('Unexpected KuCoin position or close time')
    text(item.get('type'))
    result = fields(
        item,
        'closeId symbol settleCurrency leverage type openTime closeTime openPrice closePrice marginMode positionSide side',
    )
    for key in ('pnl', 'tradeFee', 'fundingFee', 'tax', 'realisedGrossCost', 'withdrawPnl'):
        if key in item or key == 'pnl':
            value = decimal_string(item.get(key))
            number(value.removeprefix('-'))
            result[key] = value
    return result


async def position_history(api: Client, req: dm.GetPositionHistory, settle: str) -> Row:
    path = '/api/v1/history-positions'
    start, end = bounds(req, time.time_ns() // 1_000_000)
    width = 7 * 86_400_000
    data: dict[str, Row] = {}
    calls = 0
    for hi in range(end, start - 1, -width):
        lo = max(start, hi - width + 1)
        total = None
        page = 1
        while total is None or (page - 1) * POSITION_PAGE < total:
            if calls >= 256:
                raise ValueError('Excessive KuCoin position pagination')
            if calls:
                await sleep(0.1)
            calls += 1
            reply = row(
                await api.get(
                    path,
                    symbol=req.symbol,
                    **{'from': lo, 'to': hi},
                    limit=POSITION_PAGE,
                    pageId=page,
                )
            )
            entries, total = numbered(reply, page, POSITION_PAGE, total)
            for item in entries:
                key = identifier(text(item.get('closeId')))
                if key in data:
                    raise ValueError('Duplicate KuCoin close ID')
                data[key] = closed_position(item, req.symbol, lo, hi, settle)
            page += 1
    return {
        'source': path,
        'startMs': start,
        'endMs': end + 1,
        'windowField': 'closeTime',
        'data': sorted(data.values(), key=lambda r: epoch_ms(r['closeTime']), reverse=True),
    }


async def bills(api: Client, req: m.GetBills, settle: str) -> Row:
    path = '/api/v1/transaction-history'
    start, end = bounds(req, time.time_ns() // 1_000_000)
    day = 86_400_000
    calls = 0
    data: list[Row] = []
    seen: set[int] = set()
    for hi in range(end, start - 1, -day):
        lo = max(start, hi - day + 1)
        params: Row = {
            'currency': settle,
            'startAt': lo,
            'endAt': hi,
            'forward': 'false',
            'maxCount': 50,
        }
        cursor: int | None = None
        while True:
            if calls >= 256:
                raise ValueError('Excessive KuCoin ledger pagination')
            if calls:
                await sleep(0.1)
            calls += 1
            page = row(await api.get(path, **params))
            entries = rows(page.get('dataList'))
            more = page.get('hasMore')
            if type(more) is not bool or len(entries) > 50 or (more and not entries):
                raise ValueError('Incomplete KuCoin ledger page')
            offsets: list[int] = []
            for item in entries:
                offset = item.get('offset')
                if (
                    type(offset) is not int
                    or offset < 0
                    or offset in seen
                    or (cursor is not None and offset >= cursor)
                    or item.get('currency') != settle
                    or not lo <= epoch_ms(item.get('time')) <= hi
                ):
                    raise ValueError('Inconsistent KuCoin ledger entry')
                seen.add(offset)
                offsets.append(offset)
                # There is no symbol parameter. Never expose other ledger entries or remarks.
                if item.get('remark') != req.symbol:
                    continue
                text(item.get('type'))
                text(item.get('status'))
                record = fields(item, 'time type status currency')
                for key in ('amount', 'fee'):
                    value = decimal_string(item.get(key))
                    number(value.removeprefix('-'))
                    record[key] = value
                record['offset'] = str(offset)
                data.append(record)
            if not more:
                break
            cursor = min(offsets)
            params['offset'] = cursor
    return {
        'kind': req.kind,
        'source': path,
        'scope': 'exact_symbol_remark',
        'symbolCoverageVerified': False,
        'startMs': start,
        'endMs': end + 1,
        'count': len(data),
        'data': sorted(data, key=lambda entry: epoch_ms(entry['time']), reverse=True),
        'warning': f'仅列出 {settle} 流水中备注与合约代码完全相同的记录。备注不保证归属，不能据此计算完整盈亏。Pending 尚未结算。',
    }


async def completed_orders(
    api: Client, req: m.GetOrderHistory | dm.GetAlgoOrderHistory, settle: str
) -> Row:
    window = order_history.selected(req)
    path = '/api/v1/orders'
    algo = isinstance(req, dm.GetAlgoOrderHistory)
    data: list[Row] = []
    seen: set[str] = set()
    page = 1
    total = None
    while total is None or len(seen) < total:
        if page > 1:
            await sleep(0.1)
        raw = await api.get(
            path,
            status='done',
            symbol=req.symbol,
            currentPage=page,
            pageSize=50,
            startAt=window[0],
            endAt=window[1] - 1,
        )
        items, total = numbered(row(raw), page, 50, total)
        for item in items:
            key = order_id(text(item.get('id')))
            created = epoch_ms(item.get('createdAt'))
            updated = epoch_ms(item.get('updatedAt'))
            if (
                key in seen
                or item.get('symbol') != req.symbol
                or item.get('settleCurrency') != settle
                or item.get('side') not in ('buy', 'sell')
                or item.get('status') != 'done'
                or number(decimal_string(item.get('dealSize')))
                > number(decimal_string(item.get('size')))
                or item.get('isActive') is not False
                or not window[0] <= created < window[1]
                or updated < created
            ):
                raise ValueError('Unexpected KuCoin completed order')
            seen.add(key)
            triggered = item.get('stopTriggered')
            if type(triggered) is not bool:
                raise ValueError('Unexpected KuCoin stop state')
            verify_kind(item, strategy=triggered)
            if triggered != algo:
                continue
            entry = stop_record(item) if algo else fields(item, ORDER) | {'ordId': key}
            data.append(entry | {'state': 'done', 'cTime': created, 'uTime': updated})
        page += 1
    return order_history.report(
        req.symbol,
        data,
        window,
        kind=req.kind,
        source=path,
        scope='done_triggered' if algo else 'done_ordinary',
        warning='Only completed orders. Untriggered stops are excluded. Check fills and open orders separately.',
    ) | {'windowField': 'createdAt', 'excluded': len(seen) - len(data)}


async def archive(api: Client, req: m.Archive, settle: str) -> Row:
    if isinstance(req, (m.GetOrderHistory, dm.GetAlgoOrderHistory)):
        return await completed_orders(api, req, settle)
    if isinstance(req, dm.GetPositionHistory):
        return await position_history(api, req, settle)
    if isinstance(req, m.GetBills):
        return await bills(api, req, settle)
    if isinstance(req, m.GetFillHistory):
        return await fill_history(api, req, settle)
    raise UnsupportedError(req.operation)


async def query(api: Client, req: dm.ReadRequest, *, settle: str = 'USDT') -> Row:
    if isinstance(req, m.Archive):
        return {'settle': settle} | await archive(api, req, settle)
    if isinstance(req, m.GetBalance):
        item = row(await api.get('/api/v1/account-overview', currency=settle))
        if item.get('currency') != settle:
            raise ValueError('Unexpected settlement currency')
        return {
            'data': [
                fields(
                    item,
                    'currency accountEquity unrealisedPNL marginBalance positionMargin orderMargin frozenFunds availableBalance',
                )
            ]
        }
    if isinstance(req, m.GetPositions):
        return {'data': [fields(i, POSITION) for i in await positions(api, req.symbol)]}
    if isinstance(req, m.GetOrder):
        return {'data': [fields(await detail(api, req.symbol, req.order_id, req.client_id), ORDER)]}
    if isinstance(req, dm.GetAlgoOrder):
        info = await detail(api, req.symbol, req.algo_id, req.algo_client_id, strategy=True)
        return {'data': [stop_record(info)], 'scope': 'stopOrders'}
    return await activity(api, req)


async def activity(api: Client, req: dm.ReadRequest) -> Row:
    if not isinstance(req, (m.GetFills, m.GetOpenOrders, dm.GetOpenAlgoOrders)):
        raise UnsupportedError(req.operation)
    limit = recent_limit(req.limit, 100)
    params: Row = {'symbol': req.symbol, 'currentPage': 1, 'pageSize': limit}
    if isinstance(req, (m.GetOpenOrders, dm.GetOpenAlgoOrders)):
        params['status'] = 'active'
    path = (
        'orders'
        if isinstance(req, m.GetOpenOrders)
        else 'stopOrders'
        if isinstance(req, dm.GetOpenAlgoOrders)
        else 'fills'
    )
    page = row(await api.get('/api/v1/' + path, **params))
    items = rows(page.get('items'))
    if len(items) > limit or any(i.get('symbol') != req.symbol for i in items):
        raise ValueError('Unexpected KuCoin activity')
    if isinstance(req, dm.GetOpenAlgoOrders):
        if any(i.get('isActive') is not True or i.get('stopTriggered') is not False for i in items):
            raise ValueError('Unexpected active KuCoin stop state')
        for item in items:
            verify_kind(item, strategy=True)
        data = [stop_record(i) for i in items]
    else:
        data = [fields(i, FILL if path == 'fills' else ORDER) for i in items]
    return {
        'data': data,
        'scope': path,
        'possiblyTruncated': len(items) == limit or page.get('totalNum', len(items)) != len(items),
    }
