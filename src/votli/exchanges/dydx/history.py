"""dYdX Indexer history uses creation bounds, independent of order expiry."""

from datetime import datetime
from typing import TYPE_CHECKING, Literal, Self

from pydantic import Field, model_validator

from votli.core import models as m
from votli.core.rest import row, rows, text
from votli.exchanges.dydx import market, read
from votli.exchanges.dydx.indexer import amount, epoch, get, uint


if TYPE_CHECKING:
    from votli.core.values import Row


class History(read.Subaccount, m.Archive):
    limit: int = Field(default=100, ge=1, le=1000)
    created_before_or_at_height: int | None = Field(
        default=None, gt=0, le=2**53 - 1, description='Inclusive creation block height'
    )
    created_before_or_at: str | None = Field(
        default=None,
        description='Inclusive UTC creation time in ISO 8601, e.g. 2026-01-01T00:00:00Z',
    )

    @model_validator(mode='after')
    def bounds(self) -> Self:
        if self.created_before_or_at is not None:
            epoch(self.created_before_or_at)
        return self

    def filters(self) -> Row:
        params: Row = {'limit': self.limit}
        if self.created_before_or_at_height is not None:
            params['createdBeforeOrAtHeight'] = self.created_before_or_at_height
        if self.created_before_or_at is not None:
            params['createdBeforeOrAt'] = self.created_before_or_at
        return params

    def check(self, item: Row) -> int:
        read.check_scope(item, self)
        if (
            item.get('address', self.address) != self.address
            or item.get('subaccountId', self.uid) != self.uid
        ):
            raise ValueError('Indexer subaccount identity mismatch')
        height = uint(item.get('createdAtHeight'), 64)
        if (
            self.created_before_or_at_height is not None
            and height > self.created_before_or_at_height
        ):
            raise ValueError('Indexer record above requested height')
        stamp = text(item.get('createdAt'))
        epoch(stamp)
        if self.created_before_or_at and datetime.fromisoformat(stamp) > datetime.fromisoformat(
            self.created_before_or_at
        ):
            raise ValueError('Indexer record after requested timestamp')
        return height

    def report(self, spec: market.Instrument, source: str, data: list[Row]) -> Row:
        return self.scope | {
            'source': '/v4/' + source,
            'kind': self.kind,
            'instId': spec.symbol,
            'clobPairId': spec.clob_pair_id,
            'quantityUnit': 'base',
            'nativeFilters': self.filters(),
            'indexerLagPossible': True,
            'count': len(data),
            'data': data,
        }


class GetFillHistory(History):
    """One Indexer page of fills in native event order. The Indexer can lag the chain."""

    kind = 'fills'
    page: int = Field(default=1, ge=1, description='One-based Indexer page')

    @model_validator(mode='after')
    def offset(self) -> Self:
        if (self.page - 1) * self.limit > 25_000:
            raise ValueError('Indexer page offset exceeds 25,000')
        return self

    def filters(self) -> Row:
        return super().filters() | {
            'market': self.symbol,
            'marketType': 'PERPETUAL',
            'page': self.page,
        }


async def fills(req: GetFillHistory) -> Row:
    spec, _ = await market.instrument(req.symbol)
    result = row(await get('fills', req.scope | req.filters()))
    page = rows(result.get('fills'))
    total = uint(result.get('totalResults'))
    start = uint(result.get('offset'))
    if (
        uint(result.get('pageSize')) != req.limit
        or start != (req.page - 1) * req.limit
        or len(page) != min(req.limit, max(0, total - start))
    ):
        raise ValueError('Inconsistent Indexer fill page')
    data = []
    for entry in page:
        height = req.check(entry)
        if uint(entry.get('clobPairId', spec.clob_pair_id)) != spec.clob_pair_id:
            raise ValueError('Fill pair ID mismatch')
        item = read.fill(req, entry, symbol=spec.symbol)
        if item.get('liquidity') not in ('MAKER', 'TAKER'):
            raise ValueError('Invalid fill liquidity role')
        text(item.get('type'))
        item.update(createdAtHeight=height, createdAt=entry['createdAt'])
        data.append(item)
    if len({item['tradeId'] for item in data}) != len(data):
        raise ValueError('Repeated Indexer fill')
    return req.report(spec, 'fills', data) | {
        'scope': 'subaccount_market',
        'page': req.page,
        'offset': start,
        'totalResults': total,
        'hasMore': start + len(data) < total,
        'possiblyTruncated': len(data) < total,
    }


class GetPositionHistory(History):
    """Subaccount positions filtered by ticker after the native limit. Bounds apply to opening."""

    kind = 'positions'
    status: Literal['OPEN', 'CLOSED', 'LIQUIDATED'] | None = None

    def filters(self) -> Row:
        return super().filters() | ({'status': self.status} if self.status else {})


def position_record(item: Row, height: int) -> Row:
    side = item.get('side')
    closed = item.get('closedAt')
    if side not in ('LONG', 'SHORT'):
        raise ValueError('Unexpected historical position side')
    if closed is not None:
        epoch(closed)
        if item['status'] == 'OPEN' or datetime.fromisoformat(
            text(closed)
        ) < datetime.fromisoformat(text(item['createdAt'])):
            raise ValueError('Unexpected historical closing timestamp')
    result: Row = {
        'market': item['market'],
        'side': side,
        'nativeStatus': item['status'],
        'createdAt': item['createdAt'],
        'createdAtHeight': height,
        'closedAt': closed,
        'entryPrice': amount(item.get('entryPrice')),
        'exitPrice': amount(item['exitPrice']) if item.get('exitPrice') is not None else None,
    }
    for field in (
        'size',
        'maxSize',
        'sumOpen',
        'sumClose',
        'netFunding',
        'realizedPnl',
        'unrealizedPnl',
    ):
        result[field] = amount(item.get(field), signed=True)
    return result


async def positions(req: GetPositionHistory) -> Row:
    spec, _ = await market.instrument(req.symbol)
    result = row(await get('perpetualPositions', req.scope | req.filters()))
    raw = rows(result.get('positions'))
    if len(raw) > req.limit:
        raise ValueError('Oversized Indexer position history')
    data = []
    for item in raw:
        height = req.check(item)
        state = text(item.get('status'))
        if state not in ('OPEN', 'CLOSED', 'LIQUIDATED') or (req.status and state != req.status):
            raise ValueError('Position history status mismatch')
        if text(item.get('market')) != spec.symbol:
            continue
        if uint(item.get('clobPairId', spec.clob_pair_id)) != spec.clob_pair_id:
            raise ValueError('Position pair ID mismatch')
        data.append(position_record(item, height))
    return req.report(spec, 'perpetualPositions', data) | {
        'scope': 'subaccount_positions',
        'windowField': 'createdAt',
        'accountCount': len(raw),
        'accountWindow': req.limit,
        'possiblyTruncated': len(raw) == req.limit,
    }
