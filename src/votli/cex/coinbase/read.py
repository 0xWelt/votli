"""Advanced Trade cash account scope, paged identity checks and order records."""

from typing import TYPE_CHECKING

from votli import models as m
from votli.cex.coinbase.client import Client
from votli.cex.common import Row, number
from votli.cex.fees import rates, schedule
from votli.cex.rest import fields, identifier, one, row, rows, text
from votli.cex.spot import models as s
from votli.cex.spot import records


if TYPE_CHECKING:
    from collections.abc import AsyncIterator

STATES = {
    'OPEN': 'live',
    'FILLED': 'filled',
    'CANCELLED': 'canceled',
    'CANCELED': 'canceled',
    'FAILED': 'rejected',
    'EXPIRED': 'expired',
    'PENDING': 'pending',
}
HISTORY = 'orders/historical/'


async def pages(api: Client, path: str, key: str, **params: object) -> AsyncIterator[list[Row]]:
    query = dict(params)
    seen = set()
    for _ in range(100):
        data = await api.get(path, **query)
        yield rows(data.get(key))
        if data.get('has_next') is False:
            return
        cursor = text(data.get('cursor'))
        if data.get('has_next') is not True or cursor in seen:
            raise ValueError('Invalid Coinbase cursor')
        seen.add(cursor)
        query['cursor'] = cursor
    raise ValueError('Coinbase result incomplete')


async def balance(api: Client, asset: str | None) -> list[Row]:
    result: list[Row] = []
    async for items in pages(api, 'accounts', 'accounts', limit=250):
        for i in items:
            currency = s.asset(i.get('currency'))
            if (
                (asset and currency.upper() != asset.upper())
                or i.get('active') is not True
                or i.get('deleted_at')
            ):
                continue
            available, hold = row(i.get('available_balance')), row(i.get('hold'))
            if any(v.get('currency') != currency for v in (available, hold)):
                raise ValueError('Coinbase balance currency mismatch')
            result.append(
                {
                    'asset': currency,
                    'free': format(number(available.get('value')), 'f'),
                    'locked': format(number(hold.get('value')), 'f'),
                }
            )
    return result


async def fees(symbol: str, *, spot: bool) -> Row:
    if not spot:
        raise ValueError('Expected Coinbase cash')
    tier = row((await Client().get('transaction_summary', product_type='SPOT')).get('fee_tier'))
    return schedule(
        symbol,
        [rates(tier.get('maker_fee_rate'), tier.get('taker_fee_rate'))],
        scope='spot_fee_tier',
    )


def order(i: Row, symbol: str) -> Row:
    if i.get('product_type') != 'SPOT' or i.get('product_id') != symbol:
        raise ValueError('Not the requested Coinbase cash pair')
    config = row(i.get('order_configuration'))
    if len(config) != 1:
        raise ValueError('Expected one native Coinbase order')
    config_item = row(next(iter(config.values())))
    quote = i.get('size_in_quote') is True
    field = 'quote_size' if quote else 'base_size'
    state = STATES.copy()
    if i.get('pending_cancel') is True:
        state['OPEN'] = 'cancel_pending'
    elif number(i.get('filled_size')):
        state['OPEN'] = 'partially_filled'
    return records.order(
        i | {field: config_item.get(field)},
        symbol,
        client='client_order_id',
        status='status',
        key='order_id',
        quantity=field,
        filled='filled_size',
        states=state,
        validate=identifier,
        unit='quote' if quote else 'base',
        extra='created_time order_type filled_value total_fees average_filled_price',
    ) | fields(config_item, 'limit_price post_only')


async def detail(api: Client, req: m.GetOrder) -> Row:
    if req.order_id:
        response = await api.get(HISTORY + req.order_id)
        return order(row(response.get('order')), req.symbol)
    # The single-order endpoint requires an exchange ID. Search exact client IDs on native pages.
    async for data in pages(
        api, HISTORY + 'batch', 'orders', product_type='SPOT', product_ids=req.symbol, limit=100
    ):
        match = [i for i in data if i.get('client_order_id') == req.client_id]
        if match:
            return order(one(match), req.symbol)
    raise ValueError('Client ID not found in Coinbase history. Outcome remains unknown')


async def orders(api: Client, req: m.GetOrder | s.GetOpenOrders | m.GetFills) -> list[Row]:
    if isinstance(req, m.GetOrder):
        return [await detail(api, req)]
    if isinstance(req, s.GetOpenOrders):
        response = await api.get(
            HISTORY + 'batch',
            product_type='SPOT',
            product_ids=req.symbol,
            order_status='OPEN',
            limit=req.limit,
        )
        return [order(i, req.symbol) for i in rows(response.get('orders'))]
    page = await api.get(HISTORY + 'fills', product_ids=req.symbol, limit=req.limit)
    data = records.scoped(rows(page.get('fills')), req.symbol, 'product_id')
    return [
        records.fill(
            i,
            req.symbol,
            trade='trade_id',
            order_key='order_id',
            price='price',
            qty='size',
            side=text(i.get('side')),
            validate=identifier,
            extra='commission trade_time liquidity_indicator size_in_quote',
        )
        for i in data
        if i.get('trade_type') == 'FILL'
    ]
