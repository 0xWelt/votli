"""Gate futures reads. Preserve fractional contract sizes and int64 order IDs."""

import time
from typing import TYPE_CHECKING

from votli import models as m
from votli.cex.gate.client import DELIVERY
from votli.cex.rest import fields, recent_limit, row, rows, text
from votli.cex.runtime import order_id as checked_id


if TYPE_CHECKING:
    from votli.cex.common import Row
    from votli.cex.gate.client import Client


BALANCE = 'currency total available unrealised_pnl position_margin order_margin in_dual_mode position_mode'
POSITION = (
    'contract mode size leverage cross_leverage_limit pos_margin_mode value margin '
    'entry_price liq_price mark_price unrealised_pnl realised_pnl update_time'
)
ORDER = (
    'contract size price left fill_price text tif status is_reduce_only is_close reduce_only '
    'pos_margin_mode create_time finish_time finish_as tpsl_tp_trigger_price tpsl_sl_trigger_price'
)
FILL = 'id contract order_id size close_size price role fee point_fee create_time create_time_ms'
BILL = 'id contract trade_id change balance type time'
CLOSED = 'contract time side pnl pnl_pnl pnl_fund pnl_fee max_size accum_size first_open_time long_price short_price'


async def account(api: Client) -> Row:
    data = row(await api.get('accounts'))
    if data.get('currency') != api.currency:
        raise ValueError('Unexpected settlement currency')
    return data


async def permissions(api: Client) -> Row:
    # This endpoint verifies access to futures but does not declare API key write grants.
    data = await account(api)
    return fields(data, 'position_mode in_dual_mode') | {
        'authenticated': True,
        'perm': 'unknown',
        'canTrade': None,
    }


def scoped(item: Row, symbol: str, *, algo: bool = False) -> Row:
    inner = row(item.get('initial')) if algo else item
    if inner.get('contract') != symbol:
        raise ValueError('Gate contract mismatch')
    return item


def order_id(data: Row) -> str:
    value = checked_id(str(data.get('id_string', data.get('id'))))
    if 'id' in data and str(data['id']) != value:
        raise ValueError('Gate order ID mismatch')
    return value


async def positions(api: Client, symbol: str, *, one_way: bool = False) -> list[Row]:
    if one_way:
        data = scoped(row(await api.get('positions/' + symbol)), symbol)
        if data.get('mode') != 'single':
            raise ValueError('Gate position mode mismatch')
        return [data]
    return [scoped(item, symbol) for item in rows(await api.get('dual_comp/positions/' + symbol))]


async def detail(
    api: Client, symbol: str, *, algo: bool, ident: str | None, client_id: str | None = None
) -> Row:
    key = text(ident or client_id)
    data = scoped(
        row(await api.get(('price_orders/' if algo else 'orders/') + key)), symbol, algo=algo
    )
    if (ident is not None and order_id(data) != ident) or (
        client_id is not None and data.get('text') != client_id
    ):
        raise ValueError('Gate order reference mismatch')
    text(data.get('status'))
    return data


def order(item: Row, *, algo: bool) -> Row:
    info = {'id': order_id(item), 'status': text(item.get('status'))}
    if algo:
        return (
            info
            | fields(item, 'create_time finish_time finish_as trade_id order_type pos_margin_mode')
            | {
                'initial': fields(
                    row(item.get('initial')),
                    'contract size amount price tif reduce_only auto_size close',
                ),
                'trigger': fields(
                    row(item.get('trigger')), 'strategy_type price_type price rule expiration'
                ),
            }
        )
    return info | fields(item, ORDER)


async def history(api: Client, req: m.Archive) -> Row:
    path, columns = (
        ('account_book', BILL)
        if isinstance(req, m.GetBills)
        else ('position_close', CLOSED)
        if isinstance(req, m.GetPositionHistory)
        else ('my_trades_timerange', FILL)
    )
    end = time.time_ns() // 1_000_000_000
    query = {'from': end - 7 * 86400 + 1, 'to': end}
    if isinstance(req, m.GetPositionHistory) and (window := req.window()):
        query = {'from': window[0] // 1000, 'to': (window[1] + 999) // 1000}
    result: list[Row] = []
    previous: list[Row] = []
    for offset in range(0, 10000, 100):
        page = rows(await api.get(path, contract=req.symbol, **query, limit=100, offset=offset))
        if page and page == previous:
            raise ValueError('Repeated Gate history page')
        previous = page
        result.extend(fields(scoped(i, req.symbol), columns) for i in page)
        if len(page) < 100:
            return {'source': path, 'windowDays': 7, 'data': result, 'possiblyTruncated': False}
    raise ValueError('Gate history page limit reached')


def trail_data(raw: object) -> Row:
    reply = row(raw)
    if type(reply.get('code')) is not int or reply['code'] != 0:
        raise ValueError('Unexpected Gate trail response')
    return row(reply.get('data'))


def trail_info(symbol: str, item: Row) -> Row:
    scoped(item, symbol)
    if item.get('settle', 'btc' if symbol == 'BTC_USD' else 'usdt') != (
        'btc' if symbol == 'BTC_USD' else 'usdt'
    ) or item.get('status') not in ('open', 'finished'):
        raise ValueError('Unexpected Gate trail record')
    return {'id': order_id(item), 'ordType': 'trail'} | fields(
        item,
        'contract amount price_type price_offset activation_price is_gte reduce_only position_related text pos_margin_mode position_mode trigger_price suborder_id status status_code extremum_price updated_at',
    )


def trail_detail(raw: object, symbol: str, oid: str) -> Row:
    result = trail_info(symbol, row(trail_data(raw).get('order')))
    if result['id'] != oid:
        raise ValueError('Gate trail order ID mismatch')
    return result


async def trails(api: Client, req: m.GetAlgoOrder | m.GetOpenAlgoOrders) -> Row:
    if isinstance(req, m.GetAlgoOrder):
        result = await api.get('autoorder/v1/trail/detail', id=req.algo_id)
        return {'data': [trail_detail(result, req.symbol, text(req.algo_id))]}
    limit = recent_limit(req.limit, 100)
    data = trail_data(
        await api.get(
            'autoorder/v1/trail/list', contract=req.symbol, is_finished='false', page_size=limit
        )
    )
    entries = [trail_info(req.symbol, i) for i in rows(data.get('orders'))]
    if len(entries) > limit or any(i['status'] != 'open' for i in entries):
        raise ValueError('Unexpected Gate active trail list')
    return {'data': entries, 'possiblyTruncated': len(entries) >= limit}


async def query(api: Client, req: m.ReadRequest) -> Row:
    if isinstance(req, (m.GetAlgoOrder, m.GetOpenAlgoOrders)) and req.trailing:
        return await trails(api, req)
    if isinstance(req, m.GetBalance):
        return {'data': [fields(await account(api), BALANCE)]}
    if isinstance(req, m.GetTicker):
        raise TypeError('Use public ticker')
    if isinstance(req, m.GetPositions):
        mode = (await account(api)).get('position_mode')
        if api.prefix == DELIVERY and mode != 'single':
            raise ValueError('Gate delivery requires a verified single position mode')
        if mode not in ('dual', 'single'):
            raise ValueError('Unsupported Gate position mode')
        return {
            'data': [
                fields(i, POSITION)
                for i in await positions(api, req.symbol, one_way=mode == 'single')
            ]
        }
    if isinstance(req, m.Archive):
        return await history(api, req)
    return await order_query(api, req)


async def order_query(
    api: Client,
    req: m.GetOrder | m.GetAlgoOrder | m.GetFills | m.GetOpenOrders | m.GetOpenAlgoOrders,
) -> Row:
    if isinstance(req, (m.GetOrder, m.GetAlgoOrder)):
        if isinstance(req, m.GetOrder):
            data = await detail(
                api, req.symbol, algo=False, ident=req.order_id, client_id=req.client_id
            )
        else:
            data = await detail(api, req.symbol, algo=True, ident=req.algo_id)
        return {'data': [order(data, algo=isinstance(req, m.GetAlgoOrder))]}
    limit = recent_limit(req.limit, 100)
    if isinstance(req, m.GetFills):
        entries = rows(await api.get('my_trades', contract=req.symbol, limit=limit))
        return {
            'data': [fields(scoped(i, req.symbol), FILL) for i in entries],
            'possiblyTruncated': len(entries) >= limit,
        }
    return await pending_orders(api, req, limit)


async def pending_orders(
    api: Client, req: m.GetOpenOrders | m.GetOpenAlgoOrders, limit: int
) -> Row:
    result: list[Row] = []
    truncated = False
    ordinary = isinstance(req, m.GetOpenOrders)
    groups = (False, True) if ordinary and not req.ordinary_only else (not ordinary,)
    for algo in groups:
        entries = rows(
            await api.get(
                'price_orders' if algo else 'orders',
                contract=req.symbol,
                status='open',
                limit=limit,
            )
        )
        truncated = truncated or len(entries) >= limit
        for item in entries:
            if item.get('status') != 'open':
                raise ValueError('Expected an open Gate order')
            result.append(order(scoped(item, req.symbol, algo=algo), algo=algo))
    return {'data': result, 'possiblyTruncated': truncated}
