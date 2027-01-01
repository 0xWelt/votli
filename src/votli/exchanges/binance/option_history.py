"""USDT-settled EAPI archives. Exact millisecond partitions, including same-time trades."""

from asyncio import sleep
from typing import TYPE_CHECKING

from votli.core import models as m
from votli.core.rest import fields, text
from votli.core.values import epoch_ms, number, positive
from votli.exchanges.binance import client as api
from votli.exchanges.binance.fields import amount, identifier
from votli.products import order_history
from votli.products.derivatives import options


if TYPE_CHECKING:
    from votli.core.values import Row
    from votli.exchanges.binance.client import BinanceAuth

PAGE = 1000
MAX_REQUESTS = 201
ORDER = 'symbol orderId clientOrderId status price quantity executedQty avgPrice side type timeInForce reduceOnly postOnly createTime updateTime optionSide quoteAsset mmp'
FILL = 'id symbol tradeId orderId price quantity side fee realizedProfit time optionSide quoteAsset type liquidity'


def project(req: m.Archive, item: Row, series: options.Series) -> tuple[str, Row]:
    if isinstance(req, m.GetBills):
        if item.get('asset') != 'USDT':
            raise ValueError('Unexpected EAPI ledger currency')
        amount(item.get('amount'))
        text(item.get('type'))
        return identifier(item.get('id')), fields(item, 'id asset amount symbol type createDate')
    if (
        item.get('optionSide', series.kind.upper()) != series.kind.upper()
        or item.get('quoteAsset', 'USDT') != 'USDT'
        or item.get('side') not in ('BUY', 'SELL')
    ):
        raise ValueError('Unexpected EAPI option side or settlement')
    oid = identifier(item.get('orderId'))
    qty = positive(item.get('quantity'))
    if isinstance(req, m.GetFillHistory):
        positive(item.get('price'))
        identifier(item.get('tradeId'))
        amount(item.get('fee'))
        return identifier(item.get('id')), fields(item, FILL)
    status = text(item.get('status'))
    executed = number(item.get('executedQty'))
    if (
        executed > qty
        or (status == 'FILLED' and executed != qty)
        or epoch_ms(item.get('updateTime')) < epoch_ms(item.get('createTime'))
    ):
        raise ValueError('Invalid EAPI order execution or clock')
    return oid, fields(item, ORDER) | {'ordId': oid, 'state': status}


async def fetch(auth: BinanceAuth, req: m.GetFillHistory | m.GetBills | m.GetOrderHistory) -> Row:
    series = options.series('binance', req.symbol)
    params: Row = {'symbol': req.symbol}
    if isinstance(req, m.GetBills):
        endpoint, stamp = api.OPT_BILLS, 'createDate'
        params = {'currency': 'USDT'}
    elif isinstance(req, m.GetFillHistory):
        endpoint, stamp = api.OPT_FILLS, 'time'
    else:
        endpoint, stamp = api.OPT_HISTORY, 'createTime'
    calls = 0

    async def window(lo: int, hi: int) -> dict[str, Row]:
        nonlocal calls
        if calls >= MAX_REQUESTS:
            raise ValueError('EAPI history request limit exceeded')
        if calls:
            await sleep(0.1)
        calls += 1
        reply = await api.get(endpoint, auth, **params, start_time=lo, end_time=hi, limit=PAGE)
        page = api.rows(reply, None if isinstance(req, m.GetBills) else req.symbol)
        found = {}
        for item in page:
            if item.get('symbol') != req.symbol:
                continue
            key, record = project(req, item, series)
            if key in found or not lo <= epoch_ms(item.get(stamp)) <= hi:
                raise ValueError('Duplicate or out-of-range EAPI record')
            found[key] = record
        if len(page) < PAGE:
            return found
        if len(page) > PAGE or lo == hi:
            raise ValueError('Unverifiable EAPI history page')
        mid = (lo + hi) // 2
        left = await window(lo, mid)
        right = await window(mid + 1, hi)
        result = left | right
        if left.keys() & right.keys() or any(result.get(k) != v for k, v in found.items()):
            raise ValueError('Inconsistent EAPI option history')
        return result

    start, end = order_history.selected(req)
    if isinstance(req, m.GetOrderHistory) and not req.window():
        start = end - 5 * 86_400_000
    result = await window(start, end - 1)
    data = sorted(result.values(), key=lambda i: epoch_ms(i[stamp]), reverse=True)
    output: Row = {
        'source': endpoint.path,
        'scope': 'contract',
        'kind': req.kind,
        'count': len(data),
        'data': data,
        'startMs': start,
        'endMs': end,
    }
    if isinstance(req, m.GetBills):
        output.update(
            scope='contract_attributed',
            warning='EAPI may omit the symbol on older or account-wide flows. Only explicit matches are included.',
        )
    return output
