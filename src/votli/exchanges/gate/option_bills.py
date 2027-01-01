"""Account-wide option changes. The native endpoint has no contract filter."""

import re
from typing import TYPE_CHECKING, Literal, Self

from pydantic import Field, model_validator

from votli.auth.terminal import require_terminal
from votli.core import models as m
from votli.core.rest import decimal_string, rows, text
from votli.core.values import number
from votli.exchanges.gate.client import OPTIONS, OptionClient
from votli.products.history import export_history


if TYPE_CHECKING:
    from votli.core.values import Row


class GetBills(m.Exportable):
    """Read one page of option account changes, ordered by the venue."""

    from_ts: int | None = Field(default=None, ge=0, le=9_999_999_999)
    to_ts: int | None = Field(default=None, ge=0, le=9_999_999_999)
    bill_type: Literal['dnw', 'prem', 'fee', 'refr', 'set'] | None = None
    limit: int = Field(default=100, ge=1)
    offset: int = Field(default=0, ge=0)

    @model_validator(mode='after')
    def bounds(self) -> Self:
        if self.from_ts is not None and self.to_ts is not None and self.from_ts > self.to_ts:
            raise ValueError('Invalid account book window')
        return self


def report(req: GetBills, event: Row) -> Row:
    return export_history(
        event | {'action': req.operation, 'venue': 'gate', 'product': 'option'}, req.export_dir
    )


def signed(value: object) -> str:
    raw = text(value)
    number(raw.removeprefix('-'))
    return raw


def record(req: GetBills, item: Row) -> Row:
    kind = text(item.get('type'))
    stamp = decimal_string(item.get('time'))
    seconds = int(number(stamp))
    if (
        not re.fullmatch('[a-zA-Z0-9_]{1,64}', kind)
        or (req.bill_type and kind != req.bill_type)
        or not 1_000_000_000 <= seconds <= 9_999_999_999
        or (req.from_ts is not None and seconds < req.from_ts)
        or (req.to_ts is not None and seconds > req.to_ts)
    ):
        raise ValueError('Unexpected option bill scope')
    currency = None
    if kind in ('dnw', 'prem', 'fee', 'refr', 'set'):
        currency = 'USDT'
    elif kind in ('point_fee', 'point_dnw', 'point_refr'):
        currency = 'POINT'
    if item.get('currency') is not None:
        native = text(item['currency'])
        if not re.fullmatch('[A-Z0-9]{1,32}', native) or (currency and currency != native):
            raise ValueError('Unexpected bill currency')
        currency = native
    details: Row = {
        'type': kind,
        'time': stamp,
        'change': signed(item.get('change')),
        'balance': signed(item.get('balance')),
        'currency': currency,
    }
    if item.get('id') is not None:
        key = item['id']
        if type(key) not in (int, str) or not re.fullmatch(r'[A-Za-z0-9_.-]{1,128}', str(key)):
            raise ValueError('Invalid account book ID')
        details['id'] = str(key)
    # Only retain a native contract reference, never arbitrary private remarks.
    remark = item.get('text')
    if isinstance(remark, str) and re.fullmatch(
        r'[A-Z0-9]{1,24}_USDT-[0-9]{8}-[0-9]+(?:\.[0-9]+)?-[CP]:[0-9]{1,32}', remark
    ):
        details['text'] = remark
    return details


async def fetch(req: GetBills) -> Row:
    require_terminal()
    query: Row = {'offset': req.offset, 'limit': req.limit}
    if req.from_ts is not None:
        query['from'] = req.from_ts
    if req.to_ts is not None:
        query['to'] = req.to_ts
    if req.bill_type:
        query['type'] = req.bill_type
    raw = rows(await OptionClient().get('account_book', **query))
    if len(raw) > req.limit:
        raise ValueError('Unexpected Gate account book page size')
    data = [record(req, item) for item in raw]
    full = len(raw) == req.limit
    return {
        'source': OPTIONS + 'account_book',
        'scope': 'option_account',
        'kind': 'bills',
        'nativeFilters': query,
        'timeUnit': 'second',
        'offsetMayShift': True,
        'possiblyTruncated': full or req.offset > 0,
        'nextOffset': req.offset + len(raw) if full else None,
        'symbolCoverageVerified': False,
        'count': len(data),
        'data': data,
    }
