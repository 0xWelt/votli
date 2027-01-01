"""V3 signed account ledgers. Each page is one independently authorized request."""

import re

from pydantic import Field

from votli.core import models as m
from votli.core.rest import row, rows, text
from votli.core.values import Row, epoch_ms
from votli.exchanges.aster import client, market, read
from votli.exchanges.aster.auth import Auth, private
from votli.products.market.windows import inclusive


MAX_OFFSET = 100_000
MAX_LIMIT = 1000
TYPE = r'^[A-Z0-9_]+$'


class GetBills(Auth, m.Exportable, m.TimeBounds):
    """One V3 transaction or income page. Keep time bounds fixed across signatures."""

    asset: m.AssetFilter | None = None
    symbol: str | None = None
    bill_type: str | None = Field(
        default=None, pattern=TYPE, description='Native transaction type or income type'
    )
    page: int | None = Field(default=None, ge=1, description='One-based income page')
    limit: int = Field(default=100, ge=1, le=MAX_LIMIT)

    def check(self, *, cash: bool) -> None:
        self.window()
        if cash:
            if self.page is not None or self.symbol is not None:
                raise ValueError('Spot transactions accept asset and type filters')
            if self.asset is not None:
                market.token(self.asset)
            return
        if self.asset is not None:
            raise ValueError('Futures income accepts a symbol filter')
        if self.symbol is not None:
            market.token(self.symbol)
            if self.bill_type in ('TRANSFER', 'WELCOME_BONUS'):
                raise ValueError('Account-wide transfers and bonuses do not accept a symbol')
        if (self.page or 1) * self.limit > MAX_OFFSET:
            raise ValueError('Narrow the income window before paging beyond 100000 rows')


def identifier(value: object) -> str:
    if type(value) not in (str, int) or not re.fullmatch('[0-9]{1,20}', str(value)):
        raise ValueError('Invalid Aster transaction reference')
    return str(value)


def record(req: GetBills, item: Row, *, cash: bool) -> Row:
    req.check_scope(item)
    kind = text(item.get('type' if cash else 'incomeType'))
    asset = market.token(item.get('asset'))
    symbol = None if item.get('symbol') in (None, '') else market.token(item['symbol'])
    if (
        not re.fullmatch(TYPE, kind)
        or (req.bill_type and kind != req.bill_type)
        or (req.symbol and symbol != req.symbol)
        or (req.asset and asset != req.asset)
    ):
        raise ValueError('Unexpected Aster ledger scope')
    stamp = epoch_ms(item.get('time'))
    if (window := req.window()) and not window[0] <= stamp < window[1]:
        raise ValueError('Ledger entry outside requested window')
    ref = item.get('tradeId')
    return {
        'time': stamp,
        'type': kind,
        'asset': asset,
        'symbol': symbol,
        'amount': read.amount(item.get('balanceDelta' if cash else 'income')),
        'tranId': identifier(item.get('tranId')),
        'tradeId': None if ref in ('', None) else identifier(ref),
    }


def income_page(req: GetBills, reply: Row) -> tuple[list[Row], Row]:
    req.check_scope(reply)
    page = req.page or 1
    total = reply.get('total')
    raw = rows(reply.get('rows'))
    if (
        type(total) is not int
        or total < 0
        or type(reply.get('page')) is not int
        or reply['page'] != page
        or type(reply.get('limit')) is not int
        or reply['limit'] != req.limit
        or reply.get('hasMore') is not (page * req.limit < total)
        or len(raw) != max(0, min(req.limit, total - (page - 1) * req.limit))
    ):
        raise ValueError('Inconsistent Aster income pagination')
    more = reply['hasMore']
    narrow = more and (page + 1) * req.limit > MAX_OFFSET
    return raw, {
        'page': page,
        'total': total,
        'hasMore': more,
        'nextPage': page + 1 if more and not narrow else None,
        'narrowWindow': narrow,
        'possiblyTruncated': page > 1 or more,
    }


async def fetch(req: GetBills, *, cash: bool) -> Row:
    path = 'transactionHistory' if cash else 'incomePage'
    params: Row = {'limit': req.limit, **inclusive(req, 'startTime', 'endTime')}
    if req.bill_type:
        params['type' if cash else 'incomeType'] = req.bill_type
    if cash:
        if req.asset:
            params['asset'] = req.asset
        raw = rows(await private(req, path, cash=True, **params))
        if len(raw) > req.limit:
            raise ValueError('Oversized transaction history')
        meta: Row = {'possiblyTruncated': len(raw) == req.limit}
    else:
        params['page'] = req.page or 1
        if req.symbol:
            params['symbol'] = req.symbol
        raw, meta = income_page(req, row(await private(req, path, cash=False, **params)))
    data = [record(req, item, cash=cash) for item in raw]
    # A futures tranId is only unique within an income type for the account.
    keys = ('type', 'asset', 'symbol', 'tradeId', 'tranId') if cash else ('type', 'tranId')
    if len({tuple(item[key] for key in keys) for item in data}) != len(data):
        raise ValueError('Repeated Aster ledger entry')
    ordered = sorted(data, key=lambda i: epoch_ms(i['time']))
    if not cash and ordered != data:
        raise ValueError('Unexpected Aster income order')
    return {
        'kind': 'bills',
        'source': client.prefix(cash=cash) + path,
        'scope': 'asset' if req.asset else 'instrument' if req.symbol else 'account',
        'nativeFilters': params,
        'identityFields': keys,
        'startMs': req.start_time,
        'endMs': req.end_time,
        'amountField': 'balanceDelta' if cash else 'income',
        'count': len(data),
        'data': ordered,
        **meta,
    }
