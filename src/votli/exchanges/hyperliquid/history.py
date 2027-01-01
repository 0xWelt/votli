"""Address-wide HyperCore history, filtered only after resolving the product and native coin."""

from typing import Self

from pydantic import Field, model_validator

from votli.core import models as m
from votli.core.rest import row, rows, text
from votli.core.values import Row, epoch_ms
from votli.exchanges.hyperliquid.client import info
from votli.exchanges.hyperliquid.market import uint
from votli.exchanges.hyperliquid.read import Address, fill_records, order_record


ORDER_WINDOW = 2000
FILL_RETENTION = 10_000
FILL_PAGE = 2000
# Ranged info responses can also stop at 500 elements or distinct blocks.
RANGE_LIMIT = 500
type FillKey = tuple[int, str, int, int]


class GetOrderHistory(m.Archive):
    """Native coin orders within the trading address's 2,000 most recent orders across products."""

    kind = 'orders'
    address: Address


class AccountWindow(m.Request):
    address: Address
    start_time: int = Field(description='Inclusive UTC milliseconds')
    end_time: int = Field(description='Exclusive UTC milliseconds')

    @model_validator(mode='after')
    def window(self) -> Self:
        if epoch_ms(self.start_time) >= epoch_ms(self.end_time):
            raise ValueError('Specify a non-empty account history window')
        return self


class GetFillHistory(m.Archive, AccountWindow):
    """Unaggregated fills within an explicit UTC window and the last 10,000 account fills."""

    kind = 'fills'


async def archive(req: GetOrderHistory | GetFillHistory, *, coin: str, asset_id: int) -> Row:
    if isinstance(req, GetOrderHistory):
        page = await orders(req, coin, asset_id)
    else:
        page = await fills(req, coin, asset_id)
    return {
        'kind': req.kind,
        'address': req.address,
        'instId': req.symbol,
        'assetId': asset_id,
        'quantityUnit': 'base',
        **page,
    }


def matches(item: Row, coin: str, asset_id: int) -> bool:
    same = text(item.get('coin')) == coin
    if (same and uint(item.get('asset', asset_id)) != asset_id) or (
        not same and item.get('asset') == asset_id
    ):
        raise ValueError('History coin and asset disagree')
    return same


async def orders(req: GetOrderHistory, coin: str, asset_id: int) -> Row:
    raw = rows(await info('historicalOrders', user=req.address))
    if len(raw) > ORDER_WINDOW:
        raise ValueError('Unexpected historical order count')
    data = []
    seen = set()
    for state in raw:
        item = row(state.get('order'))
        if not matches(item, coin, asset_id):
            continue
        if uint(state.get('asset', asset_id)) != asset_id or any(
            text(entry.get('user', req.address)).lower() != req.address.lower()
            for entry in (state, item)
        ):
            raise ValueError('Historical order identity mismatch')
        record = order_record(item)
        updated = epoch_ms(state.get('statusTimestamp'))
        if record['orderId'] in seen or updated < epoch_ms(record['timestamp']):
            raise ValueError('Duplicate historical order or inconsistent timestamp')
        seen.add(record['orderId'])
        record.update(nativeStatus=text(state.get('status')), statusTimestamp=updated)
        data.append(record)
    return {
        'scope': 'recent_account_orders',
        'source': 'historicalOrders',
        'accountWindow': ORDER_WINDOW,
        'accountCount': len(raw),
        'possiblyTruncated': len(raw) == ORDER_WINDOW,
        'count': len(data),
        'data': data,
    }


async def fill_page(req: GetFillHistory, cursor: int) -> dict[FillKey, Row]:
    raw = rows(
        await info(
            'userFillsByTime',
            user=req.address,
            startTime=cursor,
            endTime=req.end_time - 1,
            aggregateByTime=False,
        )
    )
    if len(raw) > FILL_PAGE:
        raise ValueError('Unexpected fill page size')
    page = {}
    for item in raw:
        stamp = epoch_ms(item.get('time'))
        if not cursor <= stamp < req.end_time:
            raise ValueError('Fill outside the requested range')
        key = stamp, text(item.get('coin')), uint(item.get('tid')), uint(item.get('oid'))
        if key in page or text(item.get('user', req.address)).lower() != req.address.lower():
            raise ValueError('Duplicate or mismatched account fill')
        page[key] = item
    return page


async def fills(req: GetFillHistory, coin: str, asset_id: int) -> Row:
    cursor = req.start_time
    retained: dict[FillKey, Row] = {}
    expected: set[FillKey] = set()
    pages = 0
    stalled = False
    while True:
        page = await fill_page(req, cursor)
        pages += 1
        if not expected.issubset(page):
            raise ValueError('Missing fills at inclusive page boundary')
        for key in retained.keys() & page.keys():
            if retained[key] != page[key] or key[0] != cursor:
                raise ValueError('Inconsistent overlapping fill')
        retained.update(page)
        if len(retained) > FILL_RETENTION:
            raise ValueError('Account fills exceed native retention')
        if len(page) < RANGE_LIMIT or len(retained) == FILL_RETENTION:
            break
        # The next request must include the last millisecond. Other fills can share it.
        boundary = max(key[0] for key in page)
        if boundary == cursor:
            stalled = True
            break
        cursor = boundary
        expected = {key for key in page if key[0] == cursor}

    data = fill_records(
        [retained[k] for k in sorted(retained) if matches(retained[k], coin, asset_id)], coin
    )
    return {
        'scope': 'retained_account_fills',
        'source': 'userFillsByTime',
        'startMs': req.start_time,
        'endMs': req.end_time,
        'windowField': 'time',
        'accountWindow': FILL_RETENTION,
        'accountCount': len(retained),
        'pages': pages,
        'possiblyTruncated': stalled or len(retained) == FILL_RETENTION,
        'stalledAtMs': cursor if stalled else None,
        'warning': 'Only the latest 10,000 fills across products are available. Older coverage cannot be verified.',
        'count': len(data),
        'data': data,
    }
