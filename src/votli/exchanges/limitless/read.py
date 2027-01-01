"""Profile-scoped Limitless account and execution reads."""

import re
from typing import TYPE_CHECKING, Literal, Self

from pydantic import Field, model_validator

from votli.core import models as m
from votli.core.errors import UnsupportedError
from votli.core.rest import Call, decimal_string, fields, one, row, rows, text
from votli.core.values import number, positive
from votli.exchanges.limitless import market
from votli.exchanges.limitless.auth import Session
from votli.exchanges.limitless.client import milliseconds, uint


if TYPE_CHECKING:
    from votli.core.values import Row


class GetPermissions(m.Request):
    """Inspect wallet mode and the current token's visible scopes only."""


class GetPositions(m.Symbol):
    """Read active positions for an exact market instance."""


class GetOpenOrders(m.Symbol):
    """Newest live orders for one exact market instance."""

    limit: int = Field(default=100, ge=1, le=200)


class GetOrderHistory(m.Symbol, m.Exportable):
    """Newest orders for an exact market slug. The venue provides no pagination."""

    statuses: list[Literal['live', 'matched', 'canceled', 'unmatched']] | None = Field(
        default=None, description='Repeat for multiple states. Omit to select all four states.'
    )
    limit: int = Field(default=200, ge=1, le=200)

    @model_validator(mode='after')
    def distinct(self) -> Self:
        if self.statuses is not None and len(set(self.statuses)) != len(self.statuses):
            raise ValueError('Repeated order status')
        return self


class GetFills(m.Symbol):
    """One portfolio history page filtered to native fills on the selected market."""

    limit: int = Field(default=20, ge=1)
    cursor: str | None = Field(default=None, min_length=1, max_length=4096)


class GetOrder(m.Symbol):
    """Look up one order's execution by internal UUID or owner-scoped client ID."""

    order_id: str | None = None
    client_id: str | None = Field(default=None, min_length=1, max_length=128)

    @model_validator(mode='after')
    def reference(self) -> Self:
        if (self.order_id is None) == (self.client_id is None):
            raise ValueError('Use exactly one order ID')
        if self.order_id is not None:
            order_id(self.order_id)
        if self.client_id and self.client_id.strip() != self.client_id:
            raise ValueError('Padded client ID')
        return self


def order_id(value: object) -> str:
    if not re.fullmatch('[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}', text(value)):
        raise ValueError('Invalid Limitless order reference')
    return str(value).lower()


def clob(spec: market.Instrument) -> None:
    if spec.model != 'clob':
        raise UnsupportedError('CLOB operation unavailable for AMM', capability='clob')


def terms(data: Row, spec: market.Instrument, profile: Row) -> Row:
    if (
        data.get('marketId') != str(spec.market_id)
        or type(data.get('ownerId')) is not int
        or data['ownerId'] != profile['profileId']
    ):
        raise ValueError('Unrelated market or owner')
    quantity = decimal_string(data.get('makerAmount'))
    minimum = decimal_string(data.get('takerAmount'))
    if not number(quantity) or not number(minimum):
        raise ValueError('Empty order amount')
    return {
        'orderId': order_id(data.get('id')),
        'makerAmount': quantity,
        'takerAmount': minimum,
        'quantityUnit': 'raw',
    }


def execution(data: Row) -> Row:
    status = text(data.get('settlementStatus'))
    if (
        status
        not in (
            'UNMATCHED',
            'MATCHED',
            'MINED',
            'CONFIRMED',
            'RETRYING',
            'FAILED',
            'DELAYED',
            'CANCELED',
        )
        or type(data.get('matched')) is not bool
    ):
        raise ValueError('Missing match flag')
    raw = row(data.get('totalsRaw'))
    values = {
        k: uint(raw.get(k))
        for k in ('contractsGross', 'contractsFee', 'contractsNet', 'usdGross', 'usdFee', 'usdNet')
    }
    return fields(data, 'clientOrderId txHash tradeEventId eligibleAt matched') | {
        'settlementStatus': status,
        'totalsRaw': values,
    }


async def lookup(session: Session, req: GetOrder, spec: market.Instrument, profile: Row) -> Row:
    ref = {'orderId': order_id(req.order_id)} if req.order_id else {'clientOrderId': req.client_id}
    call = Call('/orders/status/batch', method='POST', payload={'items': [ref]})
    record = one(rows(row(await session.read(call)).get('results')))
    if (
        type(record.get('index')) is not int
        or record['index'] != 0
        or any(k in record and record[k] != v for k, v in ref.items())
    ):
        raise ValueError('Wrong status reference')
    if record.get('status') == 'not_found':
        return ref | {'status': 'unknown'}
    if record.get('status') != 'found':
        raise ValueError('Order lookup failed')
    data = row(record.get('data'))
    raw = row(data.get('order'))
    result = terms(raw, spec, profile) | execution(row(data.get('execution')))
    if (
        any(result.get(k) != v for k, v in ref.items())
        or row(raw.get('market')).get('slug') != spec.symbol
    ):
        raise ValueError('Order mismatch')
    side = raw.get('side')
    if type(side) is not int or side not in (0, 1):
        raise ValueError('Invalid order side')
    return (
        result
        | fields(raw, 'orderType price createdAt')
        | {'side': ('BUY', 'SELL')[side], 'outcome': spec.select(text(raw.get('tokenId'))).id}
    )


async def user_orders(
    session: Session, req: GetOpenOrders | GetOrderHistory, spec: market.Instrument, profile: Row
) -> Row:
    if isinstance(req, GetOpenOrders):
        statuses = ('LIVE',)
    elif req.statuses:
        statuses = tuple(s.upper() for s in req.statuses)
    else:
        statuses = ('LIVE', 'MATCHED', 'CANCELED', 'UNMATCHED')
    query = tuple(('statuses', status) for status in statuses) + (('limit', str(req.limit)),)
    path = '/markets/' + spec.symbol + '/user-orders'
    orders = rows(await session.read(Call(path, query)))
    result = []
    previous = None
    for raw in orders:
        created = milliseconds(raw.get('createdAt'))
        if (
            raw.get('status') not in statuses
            or raw.get('type') not in ('GTC', 'FAK', 'FOK')
            or raw.get('side') not in ('BUY', 'SELL')
            or number(raw.get('remainingSize')) > positive(raw.get('originalSize'))
            or number(raw.get('price')) > 1
            or (previous is not None and created > previous)
        ):
            raise ValueError('Invalid Limitless order list')
        previous = created
        result.append(
            terms(raw, spec, profile)
            | fields(
                raw, 'type status side price originalSize remainingSize createdAt clientOrderId'
            )
            | {'outcome': spec.select(text(raw.get('token'))).id}
        )
    if len(result) > req.limit or len({v['orderId'] for v in result}) != len(result):
        raise ValueError('Invalid Limitless order count')
    return {
        'data': result,
        'count': len(result),
        'possiblyTruncated': len(result) == req.limit,
        'source': path,
        'scope': 'newest_orders',
        'statuses': list(statuses),
        'limit': req.limit,
        'quantityUnit': 'raw',
        'decimals': 6,
    }


async def fills(session: Session, req: GetFills, spec: market.Instrument) -> Row:
    params: Row = {'limit': req.limit, 'market': spec.symbol}
    if req.cursor:
        params['cursor'] = req.cursor
    data = row(await session.read(Call('/portfolio/history', params)))
    cursor = data.get('nextCursor')
    records = rows(data.get('data'))
    if (cursor and text(cursor) == req.cursor) or len(records) > req.limit:
        raise ValueError('Invalid history page')
    result = []
    for raw in records:
        if row(raw.get('market')).get('slug') != spec.symbol:
            raise ValueError('Unexpected market')
        if raw.get('strategy') not in (
            'Limit Buy',
            'Limit Sell',
            'Market Buy',
            'Market Sell',
            'Buy',
            'Sell',
        ):
            continue
        index = raw.get('outcomeIndex')
        if type(index) is not int or index not in (0, 1):
            raise ValueError('Invalid fill outcome')
        result.append(
            fields(
                raw,
                'blockTimestamp orderId makerMatchId tradeEventId transactionHash strategy collateralAmount outcomeTokenAmount outcomeTokenPrice',
            )
            | {'outcome': spec.outcomes[index].id}
        )
    return {'data': result, 'nextCursor': cursor or None, 'quantityUnit': 'raw'}


async def read(req: m.Request) -> Row:
    session = Session.load()
    if isinstance(req, GetPermissions):
        profile = await session.profile()
        scopes = await session.scopes()
        return profile | {
            'scopes': scopes,
            'scopeChecked': scopes is not None,
            'authenticated': True,
            **(
                {'warning': 'Token management unavailable. Scope unverified.'}
                if scopes is None
                else {}
            ),
        }
    if isinstance(req, (GetOrder, GetOpenOrders, GetOrderHistory, GetFills, GetPositions)):
        spec = market.instrument(await market.resolve(req.symbol))
        if isinstance(req, GetFills):
            result = await fills(session, req, spec)
        elif isinstance(req, GetPositions):
            result = await inventory(session, spec)
        else:
            clob(spec)
            profile = await session.profile()
            result = (
                await lookup(session, req, spec, profile)
                if isinstance(req, GetOrder)
                else await user_orders(session, req, spec, profile)
            )
        return result | {'instId': spec.symbol}
    raise ValueError('Unknown Limitless account query')


def holding(item: Row, spec: market.Instrument) -> list[Row]:
    if 'outcomeIndex' in item:
        index = item['outcomeIndex']
        if type(index) is not int or index not in (0, 1):
            raise ValueError('Unknown position side')
        if spec.model == 'amm':
            return [
                {
                    'outcome': spec.outcomes[index].id,
                    'amount': uint(item.get('outcomeTokenAmount')),
                    'unit': 'raw',
                }
            ]
        number(item.get('size'))
        return [{'outcome': spec.outcomes[index].id, 'size': item['size'], 'unit': 'share'}]
    balances = row(item.get('tokensBalance'))
    details = row(item.get('positions'))
    result = []
    for side in spec.outcomes:
        name = side.label.lower()
        value = balances.get(name, balances.get(side.id))
        if value is not None:
            result.append(
                {'outcome': side.id, 'amount': uint(value), 'unit': 'raw'}
                | fields(
                    row(details.get(name) or {}),
                    'cost fillPrice realisedPnl unrealizedPnl marketValue',
                )
            )
    if not result:
        raise ValueError('No recognized position balances')
    return result


async def inventory(session: Session, spec: market.Instrument) -> Row:
    data = row(await session.read(Call('/portfolio/positions')))
    result = []
    if spec.event_id and data.get('group'):
        raise UnsupportedError(
            'Grouped portfolio representation unavailable', capability='group_positions'
        )
    for item in rows(data.get(spec.model)):
        raw = row(item.get('market'))
        key = raw.get('slug')
        condition = raw.get('conditionId') or raw.get('condition_id')
        if not key and not condition:
            raise ValueError('Missing portfolio identity')
        if (key and key != spec.symbol) or (condition and condition != spec.condition_id):
            if key == spec.symbol or condition == spec.condition_id:
                raise ValueError('Conflicting portfolio identity')
            continue
        result.extend(holding(item, spec))
    if len({r['outcome'] for r in result}) != len(result):
        raise ValueError('Duplicate outcome balances')
    return {'data': result}
