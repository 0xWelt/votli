"""Fixed-point values and explicit scope for Kalshi direct-member accounts."""

from typing import TYPE_CHECKING, Literal

from pydantic import Field

from votli.core import models as m
from votli.core.rest import fields, identifier, one, row, rows, text
from votli.core.values import number, positive
from votli.prediction.kalshi.auth import Session
from votli.prediction.kalshi.client import direction, page, ticker
from votli.prediction.kalshi.market import Page


if TYPE_CHECKING:
    from votli.core.values import Row


class GetPermissions(m.Request):
    """Inspect scopes and restrictions of the configured API key only."""


class Account(m.Request):
    subaccount: int = Field(
        ge=0, le=63, description='0 for the primary account, 1-63 for a subaccount'
    )


class GetBalance(Account):
    """Available balance in dollars. Omit exchange index for all shards together."""

    exchange_index: int | None = Field(default=None, ge=0)


class GetOrder(Account, m.Symbol):
    """Look up a native order ID and verify its ticker and subaccount."""

    order_id: str


class Listing(Page, Account, m.Symbol):
    def params(self) -> Row:
        return self.query() | {'subaccount': self.subaccount, 'ticker': ticker(self.symbol)}


class GetPositions(Listing):
    """Unsettled market positions, including closed markets awaiting settlement."""


class GetPositionHistory(Listing):
    """Settled positions in the current or historical store."""

    source: Literal['live', 'historical'] = 'live'


class GetOpenOrders(Listing):
    """Resting orders for this ticker and subaccount."""


class GetOrderHistory(Listing):
    """Recent orders of all statuses or a separate page from the historical store."""

    source: Literal['live', 'historical'] = 'live'


class GetFills(Listing):
    """Recent fills. Optionally filter by an exact order ID."""

    order_id: str | None = None


class GetFillHistory(Listing):
    """Archived fills for one market and subaccount."""


class GetSettlements(Listing):
    """Account settlement amounts for this ticker in fixed-point dollars."""


async def permissions(session: Session) -> Row:
    data = await session.get('/api_keys')
    record = one([k for k in rows(data.get('api_keys')) if k.get('api_key_id') == session.key_id])
    scopes = record.get('scopes')
    account = record.get('subaccount')
    if (
        record.get('key_type', session.algorithm) != session.algorithm
        or not isinstance(scopes, list)
        or not all(isinstance(s, str) and s for s in scopes)
        or (account is not None and (type(account) is not int or not 0 <= account <= 63))
    ):
        raise ValueError('Invalid API key scope')
    return {
        'algorithm': session.algorithm,
        'scopes': scopes,
        'subaccount': account,
        'fcmBound': bool(record.get('fcm_subtrader_id')),
    }


def verify(data: Row, req: GetOrder | Listing) -> None:
    if data.get('ticker') != req.symbol or data.get('market_ticker', req.symbol) != req.symbol:
        raise ValueError('Mismatched market')
    account = data.get('subaccount_number')
    if (isinstance(req, GetOrder) or account is not None) and (
        type(account) is not int or account != req.subaccount
    ):
        raise ValueError('Mismatched subaccount')


def order(data: Row) -> Row:
    state = text(data.get('status'))
    total = positive(data.get('initial_count_fp'))
    filled = number(data.get('fill_count_fp'))
    left = number(data.get('remaining_count_fp'))
    if (
        state not in ('resting', 'canceled', 'executed')
        or filled + left > total
        or (state == 'resting' and not left)
        or (state == 'executed' and left)
    ):
        raise ValueError('Inconsistent order state')
    number(data.get('yes_price_dollars'))
    number(data.get('no_price_dollars'))
    return (
        direction(data)
        | fields(
            data,
            'exchange_index client_order_id type initial_count_fp fill_count_fp remaining_count_fp yes_price_dollars no_price_dollars taker_fees_dollars maker_fees_dollars expiration_time created_time last_update_time',
        )
        | {
            'orderId': identifier(text(data.get('order_id'))),
            'state': state,
            'quantityUnit': 'contract',
        }
    )


async def lookup(session: Session, req: GetOrder) -> Row:
    ticker(req.symbol)
    oid = identifier(req.order_id)
    code, body = await session.fetch('/portfolio/orders/' + oid)
    if code == 404:
        return {'status': 'unknown', 'orderId': oid}
    if code != 200 or row(body).get('error'):
        raise ValueError('Kalshi order lookup failed')
    data = row(row(body).get('order'))
    verify(data, req)
    result = order(data)
    if result['orderId'] != oid:
        raise ValueError('Mismatched order')
    return result


def detail(req: Listing, item: Row) -> Row:
    verify(item, req)
    if isinstance(req, (GetOpenOrders, GetOrderHistory)):
        if isinstance(req, GetOpenOrders) and item.get('status') != 'resting':
            raise ValueError('Unexpected order status')
        return order(item)
    if isinstance(req, (GetFills, GetFillHistory)):
        oid = identifier(text(item.get('order_id')))
        if isinstance(req, GetFills) and req.order_id is not None and req.order_id != oid:
            raise ValueError('Unexpected fill order')
        positive(item.get('count_fp'))
        number(item.get('yes_price_dollars'))
        number(item.get('no_price_dollars'))
        return (
            direction(item)
            | fields(
                item,
                'exchange_index trade_id count_fp yes_price_dollars no_price_dollars is_taker fee_cost created_time',
            )
            | {'orderId': oid, 'fillId': text(item.get('fill_id'))}
        )
    if isinstance(req, GetSettlements):
        if item.get('market_result') not in ('yes', 'no', 'scalar'):
            raise ValueError('Missing settlement outcome')
        number(item.get('revenue_dollars'))
        return fields(
            item,
            'event_ticker exchange_index market_result yes_count_fp no_count_fp revenue_dollars fee_cost value_dollars settled_time',
        )
    position = text(item.get('position_fp'))
    number(position.removeprefix('-'))
    return fields(
        item,
        'position_fp exchange_index market_exposure_dollars realized_pnl_dollars total_traded_dollars fees_paid_dollars last_updated_ts',
    )


def route(req: Listing) -> tuple[str, str, Row]:
    params = req.params()
    if isinstance(req, GetSettlements):
        return 'portfolio', 'settlements', params
    if isinstance(req, GetPositionHistory):
        if req.source == 'historical':
            return 'historical', 'positions', params
        return 'portfolio', 'positions', params | {'settlement_status': 'settled'}
    if isinstance(req, GetPositions):
        return (
            'portfolio',
            'positions',
            params | {'settlement_status': 'unsettled', 'count_filter': 'position'},
        )
    if isinstance(req, (GetFills, GetFillHistory)):
        if isinstance(req, GetFills) and req.order_id is not None:
            params['order_id'] = identifier(req.order_id)
        return ('historical' if isinstance(req, GetFillHistory) else 'portfolio'), 'fills', params
    if isinstance(req, GetOpenOrders):
        params['status'] = 'resting'
    historical = isinstance(req, GetOrderHistory) and req.source == 'historical'
    return ('historical' if historical else 'portfolio'), 'orders', params


async def listing(session: Session, req: Listing) -> Row:
    source, name, params = route(req)
    data = await session.get('/' + source + '/' + name, **params)
    key = 'market_positions' if name == 'positions' else name
    items, cursor = page(data, key, req.limit, req.cursor)
    results = [detail(req, item) for item in items]
    identity = {'fills': 'fillId', 'orders': 'orderId'}.get(name)
    if identity and len({v[identity] for v in results}) != len(results):
        raise ValueError('Duplicate account record')
    return {'data': results, 'nextCursor': cursor, 'source': source, 'quantityUnit': 'contract'}


async def read(req: Account | GetPermissions) -> Row:
    session = Session()
    if isinstance(req, GetPermissions):
        return await permissions(session)
    if isinstance(req, GetBalance):
        params = req.model_dump(exclude_none=True)
        data = await session.get('/portfolio/balance', **params)
        number(text(data.get('balance_dollars')).removeprefix('-'))
        return params | fields(data, 'balance_dollars portfolio_value_dollars updated_ts')
    if isinstance(req, (GetOrder, Listing)):
        result = (
            await lookup(session, req) if isinstance(req, GetOrder) else await listing(session, req)
        )
        return result | {'instId': req.symbol, 'subaccount': req.subaccount}
    raise ValueError('Unexpected Kalshi account operation')
