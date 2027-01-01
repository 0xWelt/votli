"""HTX Classic V3 archives use a reverse cursor, distinct from the business ID."""

from asyncio import sleep
from typing import TYPE_CHECKING

from votli.core import models as m
from votli.core.rest import decimal_string, fields, rows, text
from votli.core.values import epoch_ms, number, positive
from votli.exchanges.htx.client import collateral, envelope
from votli.products.order_history import recent
from votli.products.receipts import order_id


if TYPE_CHECKING:
    from votli.core.values import Row
    from votli.exchanges.htx.client import Client

WINDOW = 48 * 3_600_000
MAX_REQUESTS = 201
STATES = {
    '3': 'live',
    '4': 'partially_filled',
    '5': 'partially_canceled',
    '6': 'filled',
    '7': 'canceled',
}
COMMON = 'symbol contract_code order_id_str direction offset create_date trade_volume trade_turnover fee_asset order_source real_profit'


def project(item: Row, req: m.Archive) -> tuple[str, Row]:
    if isinstance(req, m.GetBills):
        key = order_id(str(item.get('id')))
        order_id(str(item.get('type')))
        number(decimal_string(item.get('amount')).removeprefix('-'))
        return key, fields(item, 'symbol contract_code id ts type amount')
    oid = order_id(str(item.get('order_id')))
    if (
        item.get('order_id_str') != oid
        or item.get('direction') not in ('buy', 'sell')
        or item.get('offset') not in ('open', 'close')
    ):
        raise ValueError('Unexpected HTX order reference or side')
    if isinstance(req, m.GetFillHistory):
        # One taker can match multiple makers with the same match_id.
        key = text(item.get('id'))
        order_id(str(item.get('match_id')))
        positive(decimal_string(item.get('trade_price')))
        positive(decimal_string(item.get('trade_volume')))
        number(decimal_string(item.get('trade_fee')).removeprefix('-'))
        text(item.get('fee_asset'))
        return key, fields(
            item, COMMON + ' id match_id trade_price trade_fee role offset_profitloss'
        )
    state = STATES.get(str(item.get('status')))
    volume = positive(decimal_string(item.get('volume')))
    filled = number(decimal_string(item.get('trade_volume')))
    if not state or filled > volume or (state == 'filled' and filled != volume):
        raise ValueError('Unexpected HTX order status or size')
    return oid, fields(
        item,
        COMMON
        + ' status volume price order_type order_price_type lever_rate fee trade_avg_price profit is_tpsl',
    ) | {'ordId': oid, 'state': state, 'cTime': item['create_date']}


def endpoint(req: m.Archive) -> tuple[str, str, Row]:
    params: Row = {'contract': req.symbol, 'direct': 'prev'}
    stamp = 'create_date'
    if isinstance(req, m.GetBills):
        name = 'financial_record'
        stamp = 'ts'
    elif isinstance(req, m.GetFillHistory):
        name = 'matchresults'
        params.update(trade_type=0)
    else:
        name = 'hisorders'
        params.update(trade_type=0, status='0', type=1)
    if req.symbol.endswith('-USD'):
        path = f'/swap-api/v3/swap_{name}_exact'
    else:
        params['symbol'] = req.symbol[:-6]
        if isinstance(req, m.GetOrderHistory):
            params['contract_code'] = params.pop('contract')
        if isinstance(req, m.GetBills):
            params.pop('contract')
            name += '_exact'
        path = f'/api/v3/contract_{name}'
    return path, stamp, params


def include(item: Row, req: m.Archive, base: str) -> bool:
    if item.get('symbol') != base:
        raise ValueError('Unexpected HTX settlement')
    if item.get('contract_code') == req.symbol:
        return True
    if isinstance(req, m.GetBills) and not req.symbol.endswith('-USD'):
        return False
    raise ValueError('Unexpected HTX contract')


async def fetch(api: Client, req: m.GetOrderHistory | m.GetFillHistory | m.GetBills) -> Row:
    base = collateral(req.symbol)
    path, stamp, params = endpoint(req)
    start, end = (req.window() if isinstance(req, m.WindowedArchive) else None) or recent()
    calls = 0
    found: dict[str, Row] = {}
    hi = end
    while hi > start:
        lo = max(start, hi - WINDOW)
        payload: Row = {**params, 'start_time': lo, 'end_time': hi - 1}
        prev: int | None = None
        while True:
            if calls >= MAX_REQUESTS:
                raise ValueError('Excessive HTX archive pagination')
            if calls:
                await sleep(0.11)
            calls += 1
            page = rows(envelope(*await api.request(path, payload), v5=True).get('data'))
            if not page:
                break
            for item in page:
                cursor = int(order_id(str(item.get('query_id'))))
                if (prev is not None and cursor >= prev) or not lo <= epoch_ms(
                    item.get(stamp)
                ) < hi:
                    raise ValueError('Unexpected HTX history cursor or time')
                prev = cursor
                if not include(item, req, base):
                    continue
                key, record = project(item, req)
                if key in found:
                    raise ValueError('Duplicate HTX history record')
                found[key] = record
            payload['from_id'] = prev
        hi = lo
    data = sorted(found.values(), key=lambda i: epoch_ms(i[stamp]), reverse=True)
    result: Row = {
        'source': path,
        'scope': 'contract',
        'settle': base,
        'kind': req.kind,
        'startMs': start,
        'endMs': end,
        'count': len(data),
        'data': data,
    }
    if isinstance(req, m.GetOrderHistory):
        result['warning'] = (
            'HTX retains canceled API limit orders for only two hours. Creation times do not establish execution.'
        )
    if isinstance(req, m.GetBills) and not req.symbol.endswith('-USD'):
        result.update(
            scope='contract_attributed',
            warning='Only exact delivery contract codes from the asset ledger are included.',
        )
    return result
