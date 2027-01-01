"""Address-wide HyperCore history, filtered only after resolving the product and native coin."""

from votli.core import models as m
from votli.core.rest import row, rows, text
from votli.core.values import Row, epoch_ms
from votli.exchanges.hyperliquid.client import info
from votli.exchanges.hyperliquid.market import instruments, resolve, uint
from votli.exchanges.hyperliquid.read import Address, order_record


ORDER_WINDOW = 2000


class GetOrderHistory(m.GetOrderHistory):
    """Native coin orders within the trading address's 2,000 most recent orders across products."""

    address: Address


async def orders(req: GetOrderHistory, *, cash: bool) -> Row:
    market = resolve(await instruments(cash=cash), req.symbol)
    raw = rows(await info('historicalOrders', user=req.address))
    if len(raw) > ORDER_WINDOW:
        raise ValueError('Unexpected historical order count')
    data = []
    seen = set()
    for state in raw:
        item = row(state.get('order'))
        if text(item.get('coin')) != market.symbol:
            continue
        if uint(item.get('asset', market.asset_id)) != market.asset_id or (
            text(state.get('user', req.address)).lower() != req.address.lower()
        ):
            raise ValueError('Historical order identity mismatch')
        record = order_record(item)
        updated = epoch_ms(state.get('statusTimestamp'))
        if record['orderId'] in seen or updated < epoch_ms(record['timestamp']):
            raise ValueError('Duplicate historical order or inconsistent timestamp')
        seen.add(record['orderId'])
        record.update(nativeStatus=text(state.get('status')), statusTimestamp=updated)
        data.append(record)
    return {
        'kind': req.kind,
        'address': req.address,
        'instId': market.symbol,
        'assetId': market.asset_id,
        'quantityUnit': 'base',
        'scope': 'recent_account_orders',
        'source': 'historicalOrders',
        'accountWindow': ORDER_WINDOW,
        'accountCount': len(raw),
        'possiblyTruncated': len(raw) == ORDER_WINDOW,
        'count': len(data),
        'data': data,
    }
