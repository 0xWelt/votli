"""Data API v2 price observations keyed by a single protocol-specific asset."""

from decimal import Decimal
from typing import Literal, Self

from pydantic import Field, model_validator

from votli.core import models as m
from votli.core.rest import decimal_string, row, rows
from votli.core.values import Row, number
from votli.exchanges.polymarket import data, market
from votli.exchanges.polymarket.client import asset_id, get


LIMIT = 10_000
MAX_SECONDS = 253_402_300_799


class GetPriceHistory(m.Symbol):
    """Fetch one price page. Select an interval, a Unix second range, or an as-of instant."""

    outcome: str
    interval: Literal['1h', '6h', '1d', '1w', '1m', 'max', 'all'] | None = Field(
        default=None,
        description='Lookback preset. 1m means a month. Use bucket-seconds for sampling.',
    )
    start_at: int | None = Field(
        default=None, ge=0, le=MAX_SECONDS, description='Inclusive Unix seconds'
    )
    end_at: int | None = Field(
        default=None, ge=0, le=MAX_SECONDS, description='Exclusive Unix seconds'
    )
    as_of: int | None = Field(
        default=None,
        ge=0,
        le=MAX_SECONDS,
        description='Latest observation at or before this Unix second',
    )
    bucket_seconds: int | None = Field(default=None, ge=60, le=86_400)
    limit: int | None = Field(default=None, ge=0, le=LIMIT)
    cursor: str | None = Field(default=None, min_length=1, max_length=4096)

    @model_validator(mode='after')
    def check_query(self) -> Self:
        asset_id(self.outcome)
        if sum(x is not None for x in (self.interval, self.start_at, self.as_of)) != 1:
            raise ValueError('Select one interval, start or as-of instant')
        if self.end_at is not None and (
            self.start_at is None or not 0 < self.end_at - self.start_at <= 15 * 86400
        ):
            raise ValueError('Expected an increasing price range of at most 15 days')
        if self.as_of is not None and (self.cursor or self.bucket_seconds is not None):
            raise ValueError('Point-in-time reads have no cursor or bucket')
        if self.cursor and self.limit is not None:
            raise ValueError('The cursor fixes the page size')
        floor = {'max': 600, 'all': 600, '1m': 600, '1w': 300}.get(self.interval or '', 60)
        if self.bucket_seconds is not None and self.bucket_seconds < floor:
            raise ValueError('Bucket too narrow for this interval')
        return self

    def query(self) -> Row:
        values: Row = {
            'token_id': self.outcome,
            'interval': self.interval,
            'start': self.start_at,
            'end': self.end_at,
            'as_of': self.as_of,
            'bucket_seconds': self.bucket_seconds,
            'cursor': self.cursor,
            'limit': self.limit,
        }
        return {k: v for k, v in values.items() if v is not None}


def samples(req: GetPriceHistory, items: list[Row], *, resolved: bool, more: bool) -> list[Row]:
    records: list[Row] = []
    previous = -1
    for i, item in enumerate(items):
        stamp = item.get('timestamp')
        width = item.get('resolution_seconds')
        raw = item.get('price')
        if (
            type(stamp) is not int
            or not previous < stamp <= MAX_SECONDS
            or type(width) is not int
            or width < 0
        ):
            raise ValueError('Invalid price series chronology')
        if type(raw) not in (int, Decimal) or number(decimal_string(raw)) > 1:
            raise ValueError('Invalid outcome price')
        if (req.start_at is not None and stamp < req.start_at) or (
            req.as_of is not None and stamp > req.as_of
        ):
            raise ValueError('Unexpected observation time')
        # The final on-chain settlement point alone may be clamped to the exclusive end.
        if (
            req.end_at is not None
            and stamp >= req.end_at
            and not (
                stamp == req.end_at and width == 0 and resolved and not more and i == len(items) - 1
            )
        ):
            raise ValueError('Unexpected terminal price')
        records.append({'t': stamp, 'p': decimal_string(raw), 'resolutionSeconds': width})
        previous = stamp
    return records


async def history(req: GetPriceHistory) -> Row:
    spec = await market.resolve(req.symbol)
    selected = spec.select(req.outcome)
    page = await get(data.HOST, '/v2/prices-history', **req.query())
    cursor = data.continuation(page, req.cursor)
    meta = row(page.get('pagination'))
    size, offset = meta.get('limit'), meta.get('offset')
    items = rows(page.get('data'))
    if (
        type(size) is not int
        or not len(items) <= size <= LIMIT
        or (req.limit is not None and size != req.limit)
        or type(offset) is not int
        or offset < 0
        or (cursor and not items)
        or (not cursor and meta.get('next_cursor') is not None)
        or (req.as_of is not None and (cursor or len(items) > 1))
    ):
        raise ValueError('Invalid price history page')
    return {
        'instId': spec.symbol,
        'conditionId': spec.condition_id,
        'outcome': selected.id,
        'label': selected.label,
        'timestampUnit': 's',
        'source': '/v2/prices-history',
        'count': len(items),
        'history': samples(req, items, resolved=spec.resolution == 'resolved', more=bool(cursor)),
        'offset': offset,
        'nextCursor': cursor,
    }
