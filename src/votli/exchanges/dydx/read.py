"""Query dYdX subaccounts and cross-check Indexer UUIDs against native identities."""

from typing import Literal, Self
from uuid import UUID, uuid5

from pydantic import Field, field_validator, model_validator

from votli.core import models as m
from votli.core.rest import Call, fields, row, rows, text
from votli.core.values import Row, number, positive
from votli.exchanges.dydx import indexer, market
from votli.exchanges.dydx.indexer import amount, epoch, get, uint


# Indexer namespace for account and order IDs (postgres/src/helpers/uuid.ts).
NAMESPACE = UUID('0f9da948-a6fb-4c45-9edc-4685c3f3317d')


def identifier(value: object) -> str:
    key = text(value)
    if str(UUID(key)) != key:
        raise ValueError('Expected a canonical Indexer ID')
    return key


class Subaccount(m.Request):
    address: str = Field(pattern=r'^dydx1[a-z0-9]{38}$')
    subaccount: int = Field(ge=0, le=128000)

    @field_validator('address')
    @classmethod
    def owner(cls, value: str) -> str:
        from bech32 import bech32_decode, convertbits

        prefix, data = bech32_decode(value)
        if prefix != 'dydx' or data is None or len(convertbits(data, 5, 8, False) or []) != 20:
            raise ValueError('Invalid dYdX address')
        return value

    @property
    def uid(self) -> str:
        return str(uuid5(NAMESPACE, f'{self.address}-{self.subaccount}'))

    def order_uuid(self, client: int, pair: int, flags: int) -> str:
        return str(uuid5(NAMESPACE, f'{self.uid}-{client}-{pair}-{flags}'))

    @property
    def scope(self) -> Row:
        return {'address': self.address, 'subaccountNumber': self.subaccount}


class GetBalance(Subaccount):
    """One subaccount's equity, free collateral and assets."""


class GetPositions(Subaccount, m.Symbol):
    """One subaccount's open position for the selected native ticker."""


class GetOrder(Subaccount, m.Symbol):
    """Look up an Indexer UUID or the native client ID plus order flags."""

    order_id: str | None = None
    client_id: int | None = Field(default=None, ge=0, lt=1 << 32)
    order_flags: int | None = Field(default=None, ge=0, lt=1 << 32)

    @model_validator(mode='after')
    def check_id(self) -> Self:
        if self.order_id is not None:
            identifier(self.order_id)
            if self.client_id is not None or self.order_flags is not None:
                raise ValueError('Use one reference')
        elif self.client_id is None or self.order_flags is None:
            raise ValueError('Missing native order reference')
        return self


class GetOpenOrders(Subaccount, m.Symbol):
    """One Indexer state per query. Open, untriggered and provisional orders are distinct."""

    state: Literal['OPEN', 'UNTRIGGERED', 'BEST_EFFORT_OPENED'] = 'OPEN'
    limit: int = Field(default=100, ge=1, le=1000)


class GetFills(Subaccount, m.Symbol):
    """Recent fills, filtered by native ticker and subaccount."""

    limit: int = Field(default=20, ge=1, le=1000)


def check_scope(item: Row, req: Subaccount) -> None:
    if uint(item.get('subaccountNumber')) != req.subaccount:
        raise ValueError('Subaccount number mismatch')


async def account(req: GetBalance | GetPositions) -> Row:
    if isinstance(req, GetPositions):
        await market.instrument(req.symbol)
    raw = row(await get(f'addresses/{req.address}/subaccountNumber/{req.subaccount}'))
    data = row(raw.get('subaccount'))
    check_scope(data, req)
    if data.get('address') != req.address:
        raise ValueError('Subaccount address mismatch')
    if isinstance(req, GetPositions):
        ticker = market.symbol(req.symbol)
        positions = row(data.get('openPerpetualPositions'))
        if ticker not in positions:
            return {'instId': ticker, 'data': [], 'quantityUnit': 'base'}
        item = row(positions[ticker])
        check_scope(item, req)
        if (
            item.get('market') != ticker
            or item.get('side') not in ('SHORT', 'LONG')
            or item.get('status') != 'OPEN'
        ):
            raise ValueError('Unexpected open position')
        entry = fields(item, 'market side entryPrice realizedPnl unrealizedPnl netFunding')
        entry['size'] = amount(item.get('size'), signed=True)
        return {'instId': ticker, 'data': [entry], 'quantityUnit': 'base'}
    assets = []
    for name, value in row(data.get('assetPositions')).items():
        item = row(value)
        check_scope(item, req)
        if item.get('symbol') != name:
            raise ValueError('Mismatched collateral asset')
        assets.append(
            fields(item, 'symbol side assetId') | {'size': amount(item.get('size'), signed=True)}
        )
    return {
        'equity': amount(data.get('equity'), signed=True),
        'freeCollateral': amount(data.get('freeCollateral'), signed=True),
        'data': assets,
        'updatedAtHeight': uint(data.get('updatedAtHeight'), 64),
    }


def order(req: Subaccount, spec: market.Instrument, item: Row) -> Row:
    check_scope(item, req)
    client = uint(item.get('clientId'))
    flags = uint(item.get('orderFlags'))
    oid = req.order_uuid(client, spec.clob_pair_id, flags)
    if (
        item.get('ticker') != spec.symbol
        or uint(item.get('clobPairId')) != spec.clob_pair_id
        or item.get('subaccountId') != req.uid
        or item.get('id') != oid
        or item.get('side') not in ('BUY', 'SELL')
        or number(item.get('totalFilled')) > positive(item.get('size'))
    ):
        raise ValueError('Order identity or quantity mismatch')
    return fields(
        item,
        'price size side totalFilled reduceOnly postOnly type timeInForce goodTilBlock goodTilBlockTime triggerPrice',
    ) | {
        'orderId': oid,
        'clientId': client,
        'orderFlags': flags,
        'nativeStatus': text(item.get('status')),
    }


async def single(req: GetOrder, spec: market.Instrument) -> Row:
    oid = req.order_id or req.order_uuid(
        uint(req.client_id), spec.clob_pair_id, uint(req.order_flags)
    )
    code, raw = await Call('/v4/orders/' + oid).send('https://' + indexer.HOST)
    if code == 404:
        return {'status': 'unknown', 'orderId': oid, 'warning': 'Order not visible to the Indexer.'}
    if code != 200:
        raise ValueError('Indexer lookup failed')
    result = order(req, spec, row(raw))
    if result['orderId'] != oid:
        raise ValueError('Different order returned')
    return {'data': [result], 'orderId': oid}


def fill(req: Subaccount, entry: Row, *, symbol: str) -> Row:
    check_scope(entry, req)
    if (
        entry.get('market') != symbol
        or entry.get('marketType') != 'PERPETUAL'
        or entry.get('side') not in ('BUY', 'SELL')
    ):
        raise ValueError('Fill identity mismatch')
    positive(entry.get('price'))
    positive(entry.get('size'))
    return fields(entry, 'price size side orderId type liquidity') | {
        'tradeId': text(entry.get('id')),
        'fee': amount(entry.get('fee'), signed=True),
        'time': epoch(entry.get('createdAt')),
    }


async def orders(req: GetOpenOrders | GetOrder | GetFills) -> Row:
    spec, _ = await market.instrument(req.symbol)
    return await page(req, spec)


async def page(req: GetOpenOrders | GetOrder | GetFills, spec: market.Instrument) -> Row:
    if req.symbol != spec.symbol:
        raise ValueError('Mismatched listing')
    if isinstance(req, GetOrder):
        return await single(req, spec)
    params = req.scope | {'limit': req.limit}
    if isinstance(req, GetOpenOrders):
        raw = await get('orders', params | {'ticker': req.symbol, 'status': req.state})
        data = [order(req, spec, item) for item in rows(raw)]
        if any(item['nativeStatus'] != req.state for item in data):
            raise ValueError('Unexpected order state')
        key = 'orderId'
    else:
        body = row(await get('fills', params | {'market': req.symbol, 'marketType': 'PERPETUAL'}))
        data = [fill(req, item, symbol=req.symbol) for item in rows(body.get('fills'))]
        key = 'tradeId'
    if len(data) > req.limit or len({v[key] for v in data}) != len(data):
        raise ValueError('Duplicate or excess Indexer rows')
    return {'data': data, 'possiblyTruncated': len(data) == req.limit}
