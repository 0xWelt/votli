"""Public Data API v2 reads with explicit wallet and condition scoping."""

from decimal import Decimal
from typing import TYPE_CHECKING, Literal

from pydantic import Field

from votli.auth.eip712 import Address
from votli.core import models as m
from votli.core.rest import decimal_string, fields, one, row, rows, text
from votli.core.values import number
from votli.exchanges.polymarket import market
from votli.exchanges.polymarket.client import asset_id, condition, get


if TYPE_CHECKING:
    from votli.core.values import Row


HOST = 'data-api.polymarket.com'


class Page(m.Symbol):
    limit: int = Field(default=20, ge=1, le=1000)
    cursor: str | None = Field(default=None, min_length=1, max_length=4096)


class GetPositions(Page):
    """Public wallet positions for a specific Gamma market and inventory state."""

    address: Address
    state: Literal['open', 'closed', 'redeemable', 'redeemable-lost', 'mergeable'] = 'open'


class GetRecentTrades(Page):
    """One page of public taker prints. Exclude profile and counterparty details."""


def continuation(data: Row, previous: str | None) -> str | None:
    paging = row(data.get('pagination'))
    more, cursor = paging.get('has_more'), paging.get('next_cursor')
    if type(more) is not bool or (more and text(cursor) == previous):
        raise ValueError('Invalid Data API cursor')
    return text(cursor) if more else None


async def read(req: Page) -> Row:
    info = await market.resolve(req.symbol)
    query: Row = {'condition': info.condition_id}
    if req.cursor:
        query['cursor'] = req.cursor
    else:
        query['limit'] = req.limit
    if isinstance(req, GetPositions):
        query.update(user=req.address, status=req.state.upper().replace('-', '_'))
        path = '/v2/positions'
    else:
        query['taker_only'] = 'true'
        path = '/v2/trades'
    data = await get(HOST, path, **query)
    result = []
    for item in rows(data.get('data')):
        if condition(item.get('condition_id')) != info.condition_id:
            raise ValueError('Wrong prediction market')
        outcome = info.select(asset_id(item.get('token_id')))
        if item.get('outcome') != outcome.label:
            raise ValueError('Wrong outcome')
        if isinstance(req, GetPositions):
            if text(item.get('proxy_wallet')).lower() != req.address.lower():
                raise ValueError('Wrong wallet')
            number(decimal_string(item.get('current_size')))
            details = fields(
                item,
                'status current_size avg_price current_price current_value entry_cost_usdc total_cost_usdc realized_pnl unrealized_pnl total_pnl redeemable mergeable archived',
            )
        else:
            if (
                item.get('side') not in ('BUY', 'SELL')
                or number(decimal_string(item.get('price'))) > 1
                or number(decimal_string(item.get('size'))) == 0
            ):
                raise ValueError('Invalid trade')
            details = fields(item, 'side size price timestamp transaction_hash')
        result.append(details | {'outcome': outcome.id, 'label': outcome.label})
    if len(result) > (1000 if req.cursor else req.limit):
        raise ValueError('Invalid page size')
    return {
        'instId': info.symbol,
        'conditionId': info.condition_id,
        'quantityUnit': 'share',
        'data': result,
        'nextCursor': continuation(data, req.cursor),
    }


async def interest(req: m.GetOpenInterest) -> Row:
    spec = await market.resolve(req.symbol)
    page = await get(HOST, '/v2/oi', condition=spec.condition_id)
    items = rows(page.get('data'))
    result: Row = {
        'instId': spec.symbol,
        'conditionId': spec.condition_id,
        'source': '/v2/oi',
        'scope': 'condition',
        'basis': 'priced_gross',
        'quantityUnit': 'USDC',
    }
    if not items:
        return result | {
            'available': False,
            'openInterest': None,
            'warning': 'Condition unavailable from the Data API',
        }
    item = one(items)
    value = item.get('value')
    if condition(item.get('condition_id')) != spec.condition_id or type(value) not in (
        int,
        Decimal,
    ):
        raise ValueError('Unverified Polymarket open interest')
    amount = decimal_string(value)
    number(amount)
    return result | {'available': True, 'openInterest': amount}
