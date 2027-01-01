"""dYdX Indexer history uses creation bounds, independent of order expiry."""

from datetime import datetime
from decimal import Decimal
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

    def check(self, item: Row) -> int:
        read.check_scope(item, self)
        if (
            item.get('address', self.address) != self.address
            or item.get('subaccountId', self.uid) != self.uid
        ):
            raise ValueError('Indexer subaccount identity mismatch')
        epoch(item.get('createdAt'))
        return uint(item.get('createdAtHeight'), 64)

    def filters(self) -> Row:
        return {'limit': self.limit}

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


class Bounded(History):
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
        params = super().filters()
        if self.created_before_or_at_height is not None:
            params['createdBeforeOrAtHeight'] = self.created_before_or_at_height
        if self.created_before_or_at is not None:
            params['createdBeforeOrAt'] = self.created_before_or_at
        return params

    def check(self, item: Row) -> int:
        height = super().check(item)
        if (
            self.created_before_or_at_height is not None
            and height > self.created_before_or_at_height
        ):
            raise ValueError('Indexer record above requested height')
        stamp = text(item.get('createdAt'))
        if self.created_before_or_at and datetime.fromisoformat(stamp) > datetime.fromisoformat(
            self.created_before_or_at
        ):
            raise ValueError('Indexer record after requested timestamp')
        return height


class Paged(History):
    page: int = Field(default=1, ge=1, description='One-based Indexer page')

    @model_validator(mode='after')
    def offset(self) -> Self:
        if (self.page - 1) * self.limit > 25_000:
            raise ValueError('Indexer page offset exceeds 25,000')
        return self

    async def load_page(self, source: str) -> tuple[list[Row], Row]:
        result = row(await get(source, self.scope | self.filters()))
        page = rows(result.get(source))
        total = uint(result.get('totalResults'))
        start = uint(result.get('offset'))
        if (
            uint(result.get('pageSize')) != self.limit
            or start != (self.page - 1) * self.limit
            or len(page) != min(self.limit, max(0, total - start))
        ):
            raise ValueError('Inconsistent Indexer page')
        return page, {
            'scope': 'subaccount_market',
            'page': self.page,
            'offset': start,
            'totalResults': total,
            'hasMore': start + len(page) < total,
            'possiblyTruncated': len(page) < total,
        }


class GetFillHistory(Bounded, Paged):
    """One Indexer page of fills in native event order. The Indexer can lag the chain."""

    kind = 'fills'

    def filters(self) -> Row:
        return super().filters() | {
            'market': self.symbol,
            'marketType': 'PERPETUAL',
            'page': self.page,
        }


async def fills(req: GetFillHistory) -> Row:
    spec, _ = await market.instrument(req.symbol)
    page, metadata = await req.load_page('fills')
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
    return req.report(spec, 'fills', data) | metadata


class GetFundingPayments(Paged):
    """Read signed Indexer funding payments for one subaccount and perpetual ticker."""

    kind = 'funding_payments'
    created_on_or_after: str | None = Field(
        default=None, description='Inclusive UTC creation time in ISO 8601'
    )
    show_zero_payments: bool = Field(
        default=False, description='Include zero-value funding payments'
    )

    @model_validator(mode='after')
    def lower_bound(self) -> Self:
        if self.created_on_or_after is not None:
            epoch(self.created_on_or_after)
        return self

    def filters(self) -> Row:
        params = super().filters() | {'ticker': self.symbol, 'page': self.page}
        if self.created_on_or_after is not None:
            params['createdOnOrAfter'] = self.created_on_or_after
        if self.show_zero_payments:
            params['showZeroPayments'] = 'true'
        return params


async def funding(req: GetFundingPayments) -> Row:
    spec, market_data = await market.instrument(req.symbol)
    page, metadata = await req.load_page('fundingPayments')
    data: list[Row] = []
    previous = None
    expected = market_data.get('perpetualId')
    for entry in page:
        height = req.check(entry)
        stamp = text(entry.get('createdAt'))
        pid = uint(entry.get('perpetualId'))
        if expected is None:
            expected = pid
        if (
            entry.get('ticker') != spec.symbol
            or pid != uint(expected)
            or (previous is not None and height >= previous)
            or (
                req.created_on_or_after
                and datetime.fromisoformat(stamp) < datetime.fromisoformat(req.created_on_or_after)
            )
        ):
            raise ValueError('Unexpected funding market, order or time')
        previous = height
        size = amount(entry.get('size'), signed=True)
        payment = amount(entry.get('payment'), signed=True)
        price = amount(entry.get('oraclePrice'))
        if (
            not Decimal(size)
            or not Decimal(price)
            or entry.get('side') != ('LONG' if Decimal(size) > 0 else 'SHORT')
            or (not req.show_zero_payments and not Decimal(payment))
        ):
            raise ValueError('Invalid Indexer funding payment')
        data.append(
            {
                'perpetualId': pid,
                'createdAtHeight': height,
                'createdAt': stamp,
                'side': entry['side'],
                'size': size,
                'oraclePrice': price,
                'payment': payment,
                'rate': amount(entry.get('rate'), signed=True),
                'fundingIndex': amount(entry.get('fundingIndex'), signed=True),
            }
        )
    return (
        req.report(spec, 'fundingPayments', data)
        | metadata
        | {
            'settle': spec.settle,
            'positivePayment': 'credit',
            'includesZeroPayments': req.show_zero_payments,
            'offsetMayShift': True,
        }
    )


class GetPositionHistory(Bounded):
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
