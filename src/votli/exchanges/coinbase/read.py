"""Advanced Trade cash account scope, paged identity checks and order records."""

from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

from votli.core import models as m
from votli.core.rest import fields, identifier, one, row, rows, text
from votli.core.values import Row, number
from votli.exchanges.coinbase import market
from votli.exchanges.coinbase.client import PATH, Client
from votli.products.fees import rates, schedule
from votli.products.spot import models as s
from votli.products.spot import records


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
    'CANCEL_QUEUED': 'cancel_pending',
    'EDIT_QUEUED': 'edit_pending',
    'QUEUED': 'pending',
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
    attached = row(i.get('attached_order_configuration') or {})
    bracket = attached.get('trigger_bracket_gtc')
    quote = i.get('size_in_quote') is True
    field = 'quote_size' if quote else 'base_size'
    state = STATES.copy()
    if i.get('pending_cancel') is True:
        state['OPEN'] = 'cancel_pending'
    elif number(i.get('filled_size')):
        state['OPEN'] = 'partially_filled'
    return (
        records.order(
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
            extra='created_time order_type filled_value total_fees average_filled_price attached_order_id originating_order_id trigger_status',
        )
        | fields(config_item, 'limit_price post_only stop_trigger_price stop_price stop_direction')
        | ({'bracket': fields(row(bracket), 'limit_price stop_trigger_price')} if bracket else {})
        | {
            'configuration': identifier(next(iter(config))),
            'hasAttached': bool(
                i.get('attached_order_id') or i.get('attached_order_configuration')
            ),
        }
    )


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
    return [fill(i, req.symbol) for i in data if i.get('trade_type') == 'FILL']


def fill(item: Row, symbol: str) -> Row:
    if item.get('product_type', 'SPOT') != 'SPOT':
        raise ValueError('Expected a Coinbase cash fill')
    quote = item.get('size_in_quote')
    if type(quote) is not bool:
        raise ValueError('Unexpected Coinbase fill unit')
    data = records.fill(
        item,
        symbol,
        trade='trade_id',
        order_key='order_id',
        price='price',
        qty='size',
        side=text(item.get('side')),
        validate=identifier,
        extra='commission trade_time sequence_timestamp liquidity_indicator size_in_quote entry_id',
    )
    if quote:
        data['quantityUnit'] = 'quote'
    return data


def timestamp(ms: int) -> str:
    instant = datetime.fromtimestamp(ms // 1000, UTC) + timedelta(milliseconds=ms % 1000)
    return instant.isoformat(timespec='milliseconds').replace('+00:00', 'Z')


async def fill_history(api: Client, symbol: str, window: tuple[int, int] | None) -> Row:
    path = HISTORY + 'fills'
    archive = records.FillHistory(symbol, PATH + path, 'tradeTimeMs', window)
    params: Row = {
        'product_ids': symbol,
        'start_sequence_timestamp': timestamp(archive.start - 1),
        'end_sequence_timestamp': timestamp(archive.end),
        'limit': 100,
    }

    async def page(cursor: str | None) -> tuple[list[Row], str | None]:
        query = params | ({'cursor': cursor} if cursor else {})
        result = await api.get(path, **query)
        items = records.scoped(rows(result.get('fills')), symbol, 'product_id')
        if len(items) > 100:
            raise ValueError('Oversized Coinbase fills page')
        token = result.get('cursor')
        if 'has_next' in result and type(result['has_next']) is not bool:
            raise ValueError('Unexpected Coinbase page metadata')
        if result.get('has_next') is False:
            return items, None
        if token in ('', None):
            if result.get('has_next') is True or len(items) == 100:
                raise ValueError('Unconfirmed final Coinbase fill page')
            return items, None
        return items, text(token)

    excluded = 0
    async for items in records.pages(page):
        for item in items:
            if text(item.get('trade_type')) != 'FILL':
                excluded += 1
                continue
            stamp = market.milliseconds(item.get('trade_time'))
            if stamp in (archive.start - 1, archive.end):
                continue
            archive.add(fill(item, symbol) | {'tradeTimeMs': stamp})
    return archive.report() | {'excluded': excluded}


async def order_history(api: Client, symbol: str, window: tuple[int, int] | None) -> Row:
    path = HISTORY + 'batch'
    archive = records.OrderHistory(symbol, PATH + path, 'createdMs', window)
    async for items in pages(
        api,
        path,
        'orders',
        product_type='SPOT',
        product_ids=symbol,
        order_placement_source='RETAIL_ADVANCED',
        start_date=timestamp(archive.start),
        end_date=timestamp(archive.end),
        limit=100,
    ):
        if len(items) > 100:
            raise ValueError('Oversized Coinbase order page')
        for item in items:
            if item.get('order_placement_source', 'RETAIL_ADVANCED') != 'RETAIL_ADVANCED':
                raise ValueError('Unexpected Coinbase order source')
            if type(item.get('size_in_quote')) is not bool:
                raise ValueError('Unknown Coinbase order unit')
            archive.add(
                order(item, symbol) | {'createdMs': market.milliseconds(item.get('created_time'))}
            )
    return archive.report() | {
        'scope': 'RETAIL_ADVANCED',
        'warning': 'Only Advanced Trade orders visible to the current portfolio and source.',
    }
