"""CLOB reads preserve maker legs, native matching state and settlement status."""

import re
from typing import TYPE_CHECKING

from pydantic import Field

from votli.auth.eip712 import Address
from votli.core import models as m
from votli.core.rest import Call, fields, row, rows, text
from votli.core.values import number, positive
from votli.exchanges.polymarket import market
from votli.exchanges.polymarket.auth import Session
from votli.exchanges.polymarket.client import asset_id, condition


if TYPE_CHECKING:
    from votli.core.values import Row


class Auth(m.Request):
    signer: Address


class GetPermissions(Auth):
    """Query the CLOB closed-only flag for this signer."""


class GetBalance(Auth):
    """Read cached CLOB collateral or one outcome balance and its raw allowances."""

    signature_type: int = Field(ge=0, le=3)
    symbol: str | None = None
    outcome: str | None = None


class Scope(Auth, m.Symbol):
    maker: Address


class GetOrder(Scope):
    """Reconcile one CLOB order by hash, funding address and market."""

    order_id: str = Field(pattern=r'^0x[0-9a-fA-F]{64}$')


class GetOpenOrders(Scope):
    """List resting orders for one market. Follow the native continuation cursor."""

    outcome: str | None = None
    cursor: str | None = Field(default=None, min_length=1, max_length=4096)


class GetFills(Scope):
    """List signer trades for this market with only the requested maker's own legs."""

    cursor: str | None = Field(default=None, min_length=1, max_length=4096)


def order_id(raw: object) -> str:
    if not re.fullmatch('0x[a-fA-F0-9]{64}', text(raw)):
        raise ValueError('Invalid order hash')
    return str(raw).lower()


def uint(raw: object) -> str:
    if not re.fullmatch('[0-9]{1,78}', text(raw)) or int(str(raw)) >= 2**256:
        raise ValueError('Invalid raw amount')
    return str(raw)


async def balance(session: Session, req: GetBalance) -> Row:
    params: Row = {'signature_type': req.signature_type, 'asset_type': 'COLLATERAL'}
    if (req.outcome is None) != (req.symbol is None):
        raise ValueError('Specify both symbol and outcome for conditional balances')
    if req.outcome is not None and req.symbol is not None:
        info = await market.resolve(req.symbol)
        params.update(
            asset_type='CONDITIONAL-V2' if info.version == 'v2' else 'CONDITIONAL',
            token_id=info.select(req.outcome).id,
        )
    data = await session.read(Call('/balance-allowance', params))
    allowances = {}
    for spender, amount in row(data.get('allowances')).items():
        if not re.fullmatch('0x[a-fA-F0-9]{40}', spender) or spender.lower() in allowances:
            raise ValueError('Invalid allowance spender')
        allowances[spender.lower()] = uint(amount)
    return params | {
        'balance': uint(data.get('balance')),
        'allowances': allowances,
        'quantityUnit': 'raw',
    }


def terms(item: Row, info: market.Instrument, maker: str) -> Row:
    key = info.select(asset_id(item.get('asset_id')))
    if (
        text(item.get('maker_address')).lower() != maker.lower()
        or item.get('side') not in ('BUY', 'SELL')
        or positive(item.get('price')) >= 1
    ):
        raise ValueError('Mismatched order terms')
    return {'outcome': key.id, 'label': key.label, 'side': item['side'], 'price': item['price']}


def order(item: Row, info: market.Instrument, maker: str) -> Row:
    if condition(item.get('market')) != info.condition_id:
        raise ValueError('Wrong condition')
    total = positive(item.get('original_size'))
    matched = number(item.get('size_matched'))
    if matched > total:
        raise ValueError('Overfilled order')
    return (
        terms(item, info, maker)
        | fields(item, 'original_size size_matched expiration order_type created_at')
        | {
            'orderId': order_id(item.get('id')),
            'state': text(item.get('status')),
            'unmatchedSize': format(total - matched, 'f'),
            'quantityUnit': 'share',
        }
    )


async def lookup(session: Session, req: GetOrder, info: market.Instrument) -> Row:
    key = order_id(req.order_id)
    status, body = await session.send(Call('/data/order/' + key))
    if status == 404 or (status == 200 and body is None):
        return {'status': 'unknown', 'orderId': key}
    if status != 200:
        raise ValueError('CLOB lookup failed')
    result = order(row(body), info, req.maker)
    if result['orderId'] != key:
        raise ValueError('Wrong order ID')
    return result


def fill(item: Row, info: market.Instrument, maker: str) -> Row:
    if condition(item.get('market')) != info.condition_id:
        raise ValueError('Wrong trade market')
    role = item.get('trader_side')
    if role == 'TAKER':
        legs = [
            terms(item, info, maker)
            | {'orderId': order_id(item.get('taker_order_id')), 'size': item.get('size')}
        ]
    elif role == 'MAKER':
        legs = [
            terms(leg, info, maker)
            | {'orderId': order_id(leg.get('order_id')), 'size': leg.get('matched_amount')}
            for leg in rows(item.get('maker_orders'))
            if text(leg.get('maker_address')).lower() == maker.lower()
        ]
    else:
        raise ValueError('Missing trade role')
    if not legs or len({leg['orderId'] for leg in legs}) != len(legs):
        raise ValueError('Missing or ambiguous fills')
    for leg in legs:
        positive(leg['size'])
    return fields(item, 'match_time match_time_micro last_update transaction_hash') | {
        'tradeId': text(item.get('id')),
        'role': role,
        'state': text(item.get('status')),
        'legs': legs,
    }


async def page(
    session: Session,
    req: GetOpenOrders | GetFills,
    info: market.Instrument,
    *,
    window: tuple[int, int] | None = None,
) -> Row:
    query: Row = {'market': info.condition_id}
    if req.cursor:
        if req.cursor == 'LTE=':
            raise ValueError('End of CLOB results')
        query['next_cursor'] = req.cursor
    if isinstance(req, GetFills):
        query['maker_address'] = req.maker
        if window:
            start, end = window
            query.update(after=start // 1000 - 1, before=(end + 999) // 1000)
        path = '/data/trades'
    else:
        if req.outcome is not None:
            query['asset_id'] = info.select(req.outcome).id
        path = '/data/orders'
    data = await session.read(Call(path, query))
    items = rows(data.get('data'))
    cursor = text(data.get('next_cursor'))
    if cursor == req.cursor or type(data.get('count')) is not int or data['count'] != len(items):
        raise ValueError('Invalid CLOB page')
    if isinstance(req, GetFills):
        records = [fill(v, info, req.maker) for v in items]
        identity = 'tradeId'
    else:
        records = [order(v, info, req.maker) for v in items]
        if any(
            v['state'] != 'LIVE' or (req.outcome is not None and v['outcome'] != req.outcome)
            for v in records
        ):
            raise ValueError('Unexpected resting order')
        identity = 'orderId'
    if len({v[identity] for v in records}) != len(records):
        raise ValueError('Duplicate CLOB record')
    return {'data': records, 'nextCursor': None if cursor == 'LTE=' else cursor}


async def read(req: Auth) -> Row:
    session = Session.load(req.signer)
    if isinstance(req, GetPermissions):
        data = await session.read(Call('/auth/ban-status/closed-only'))
        if type(data.get('closed_only')) is not bool:
            raise ValueError('Missing account restriction')
        return {'closedOnly': data['closed_only']}
    if isinstance(req, GetBalance):
        return await balance(session, req)
    if isinstance(req, (GetOpenOrders, GetFills, GetOrder)):
        info = await market.resolve(req.symbol)
        result = (
            await lookup(session, req, info)
            if isinstance(req, GetOrder)
            else await page(session, req, info)
        )
        return {
            'instId': info.symbol,
            'conditionId': info.condition_id,
            'maker': req.maker,
        } | result
    raise ValueError('Unknown CLOB request')
