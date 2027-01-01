"""Read one wallet's Data API history without inferring a live position or a cash receipt."""

from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from typing import TYPE_CHECKING, Self

from pydantic import Field, model_validator

from votli.auth.eip712 import Address
from votli.core import models as m
from votli.core.rest import decimal_string, row, rows, text
from votli.exchanges.polymarket import data
from votli.exchanges.polymarket.client import asset_id, condition, get


if TYPE_CHECKING:
    from votli.core.values import Row


class WalletPage(m.Exportable):
    address: Address
    limit: int | None = Field(default=None, ge=1, le=1000)
    cursor: str | None = Field(default=None, min_length=1, max_length=4096)

    @model_validator(mode='after')
    def check_page(self) -> Self:
        if self.cursor and self.limit is not None:
            raise ValueError('The cursor already carries the page size')
        return self

    async def fetch(self, path: str, **params: object) -> tuple[list[Row], Row, Row]:
        query: Row = {'user': self.address, **params}
        if self.cursor:
            query['cursor'] = self.cursor
        else:
            query['limit'] = self.limit or 100
        result = await get(data.HOST, path, **query)
        paging = row(result.get('pagination'))
        limit = integer(paging.get('limit'))
        offset = integer(paging.get('offset'))
        cursor = data.continuation(result, self.cursor)
        items = rows(result.get('data'))
        if (
            not 1 <= limit <= 1000
            or (not self.cursor and (limit != query['limit'] or offset))
            or len(items) > limit
            or (cursor and not items)
            or (not cursor and paging.get('next_cursor'))
        ):
            raise ValueError('Inconsistent Data API page')
        for item in (result, *items):
            if text(item.get('proxy_wallet', self.address)).lower() != self.address.lower():
                raise ValueError('Wallet mismatch')
        return (
            items,
            result,
            {
                'source': path,
                'address': self.address,
                'offset': offset,
                'pageSize': limit,
                'nextCursor': cursor,
                'possiblyTruncated': bool(cursor or self.cursor),
            },
        )


class GetPositionsSnapshot(WalletPage):
    """One page for a closed UTC day, excluding positions of 0.1 share or less."""

    date: str = Field(
        pattern=r'^[0-9]{4}-[0-9]{2}-[0-9]{2}$', description='Closed UTC day, YYYY-MM-DD'
    )

    @model_validator(mode='after')
    def closed_day(self) -> Self:
        if date.fromisoformat(self.date) >= datetime.now(UTC).date():
            raise ValueError('Select a closed UTC day')
        return self

    @property
    def cut(self) -> datetime:
        return datetime.combine(date.fromisoformat(self.date), time.min, UTC) + timedelta(days=1)


def integer(value: object) -> int:
    if type(value) is not int or value < 0:
        raise ValueError('Expected an unsigned integer')
    return value


def amount(value: object) -> str:
    if type(value) not in (Decimal, int) or Decimal(decimal_string(value)) < 0:
        raise ValueError('Expected a non-negative Data API number')
    return decimal_string(value)


def position(item: Row) -> Row:
    source = text(item.get('price_source'))
    size = amount(item.get('size'))
    price = amount(item.get('price'))
    if (
        source not in ('mark', 'settlement', 'basis')
        or Decimal(size) <= Decimal('0.1')
        or (source != 'basis' and Decimal(price) > 1)
    ):
        raise ValueError('Invalid snapshot size or valuation')
    return {
        'asset': asset_id(item.get('asset')),
        'module': integer(item.get('module')),
        'conditionId': condition(item['condition_id'])
        if item.get('condition_id') is not None
        else None,
        'outcome': text(item['outcome']) if item.get('outcome') is not None else None,
        'size': size,
        'price': price,
        'priceSource': source,
        'avgPrice': amount(item.get('avg_price')),
        'costBasis': amount(item.get('cost_basis')),
        'value': amount(item.get('value')),
    }


async def snapshot(req: GetPositionsSnapshot) -> Row:
    items, result, metadata = await req.fetch('/v2/positions/snapshot', date=req.date)
    records = [position(i) for i in items]
    if len({(i['module'], i['asset']) for i in records}) != len(records):
        raise ValueError('Repeated snapshot position')
    if req.cursor and result.get('summary') is not None:
        raise ValueError('Unexpected daily totals on a continuation')
    if not req.cursor:
        summary = row(result.get('summary'))
        total = integer(summary.get('positions'))
        if (
            summary.get('date') != req.date
            or datetime.fromisoformat(text(summary.get('cut'))) != req.cut
            or total < len(records)
            or (total > len(records)) != bool(metadata['nextCursor'])
        ):
            raise ValueError('Inconsistent daily totals')
        by_source = row(summary.get('value_by_source'))
        metadata['summary'] = {
            'closedBlock': integer(summary.get('closed_block')),
            'positions': total,
            'costBasis': amount(summary.get('cost_basis')),
            'value': amount(summary.get('value')),
            'valueBySource': {
                key: amount(by_source.get(key)) for key in ('mark', 'settlement', 'basis')
            },
        }
    return metadata | {
        'scope': 'wallet',
        'date': req.date,
        'cut': req.cut.isoformat(),
        'quantityUnit': 'share',
        'valueUnit': 'USDC',
        'minimumSizeExclusive': '0.1',
        'count': len(records),
        'data': records,
    }
