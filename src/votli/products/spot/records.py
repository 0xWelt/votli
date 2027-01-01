"""Validate product identity and keep private fields on a strict allowlist."""

import time
from asyncio import sleep
from typing import TYPE_CHECKING

from votli.core.rest import fields, identifier, text
from votli.core.values import Row, epoch_ms, number, positive
from votli.products.receipts import order_id


if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Awaitable, Callable


def scoped(items: list[Row], symbol: str, key: str = 'symbol') -> list[Row]:
    if any(i.get(key) != symbol for i in items):
        raise ValueError('Spot symbol mismatch')
    return items


def reference(item: Row, key: str) -> str:
    value = item.get(key)
    if type(value) is int and value >= 0:
        return str(value)
    return text(value)


def order(
    item: Row,
    symbol: str,
    *,
    client: str,
    status: str,
    quantity: str,
    filled: str,
    states: dict[str, str],
    extra: str = '',
    key: str = 'orderId',
    validate: Callable[[str], str] = order_id,
    unit: str | None = 'base',
) -> Row:
    state = text(item.get(status))
    oid = validate(reference(item, key))
    size = item.get(quantity)
    done = item.get(filled)
    result = fields(item, extra) | {
        'instId': symbol,
        'ordId': oid,
        'state': states.get(state, 'unknown'),
        'nativeStatus': state,
    }
    if item.get(client):
        result['clOrdId'] = text(item[client])
    if size not in ('', None):
        number(size)
        result.update(sz=size, quantityUnit=unit)
    if done not in ('', None):
        number(done)
        result.update(accFillSz=done, fillUnit='base')
    if item.get('side') is not None:
        side = text(item['side']).lower()
        if side not in ('buy', 'sell'):
            raise ValueError('Invalid spot side')
        result['side'] = side
    return result


def fill(
    item: Row,
    symbol: str,
    *,
    trade: str,
    price: str,
    qty: str,
    side: str,
    order_key: str = 'orderId',
    extra: str = '',
    validate: Callable[[str], str] = order_id,
) -> Row:
    if side.lower() not in ('buy', 'sell'):
        raise ValueError('Invalid spot fill side')
    raw = text(item.get(price))
    size = text(item.get(qty))
    positive(raw)
    positive(size)
    return fields(item, extra) | {
        'instId': symbol,
        'tradeId': reference(item, trade),
        'ordId': validate(reference(item, order_key)),
        'side': side.lower(),
        'px': raw,
        'sz': size,
        'quantityUnit': 'base',
    }


def my_trade(item: Row, symbol: str, *, validate: Callable[[str], str] = order_id) -> Row:
    buyer = item.get('isBuyer')
    if type(buyer) is not bool:
        raise ValueError('Unknown spot fill side')
    return fill(
        item,
        symbol,
        trade='id',
        price='price',
        qty='qty',
        side='buy' if buyer else 'sell',
        extra='commission commissionAsset time quoteQty',
        validate=validate,
    )


async def pages(
    fetch: Callable[[str | None], Awaitable[tuple[list[Row], str | None]]], *, delay: float = 0.25
) -> AsyncIterator[list[Row]]:
    """Follow opaque exchange cursors, fail closed on a stalled or cycling archive."""
    cursor = None
    seen = set()
    for _ in range(256):
        if cursor is not None:
            await sleep(delay)
        items, cursor = await fetch(cursor)
        if cursor is not None and (not cursor or cursor in seen):
            raise ValueError('Repeated spot archive cursor')
        yield items
        if cursor is None:
            return
        seen.add(cursor)
    raise ValueError('Incomplete spot archive')


DAY = 86_400_000


def validate_window(window: tuple[int, int] | None, retention: int | None) -> None:
    if window is None:
        return
    start, end = window
    now = time.time_ns() // 1_000_000
    if end > now or end - start > 7 * DAY:
        raise ValueError('Select a past spot window of at most seven days')
    if retention and start < now - retention * DAY:
        raise ValueError(f'Select a window within the last {retention} days')


class History:
    """Freeze a UTC window and require distinct, scoped rows."""

    kind: str
    selector = 'instId'

    def __init__(
        self, symbol: str, source: str, timestamp: str, window: tuple[int, int] | None = None
    ) -> None:
        self.symbol = symbol
        self.source = source
        self.timestamp = timestamp
        self.now = time.time_ns() // 1_000_000
        self.start, self.end = window or (self.now - 7 * DAY, self.now)
        self.data: dict[tuple[str, str], Row] = {}

    @staticmethod
    def _key(record: Row) -> tuple[str, str]:
        raise NotImplementedError

    def add(self, record: Row) -> None:
        key = self._key(record)
        stamp = epoch_ms(record.get(self.timestamp))
        if (
            record.get(self.selector) != self.symbol
            or key in self.data
            or not self.start <= stamp < self.end
        ):
            raise ValueError('Duplicate or out-of-scope spot record')
        self.data[key] = record

    async def partition(
        self, fetch: Callable[[int, int], Awaitable[list[Row]]], *, width: int, limit: int
    ) -> Row:
        """Split full time pages when a native ID cursor cannot be combined with dates."""
        calls = 0

        async def collect(start: int, stop: int) -> None:
            nonlocal calls
            if calls >= 256:
                raise ValueError('Spot history request limit reached')
            if calls:
                await sleep(0.25)
            calls += 1
            page = await fetch(start, stop)
            if len(page) > limit:
                raise ValueError('Oversized spot page')
            seen = {self._key(row): row for row in page}
            if len(seen) != len(page) or any(
                not start <= epoch_ms(row.get(self.timestamp)) < stop for row in page
            ):
                raise ValueError('Duplicate or out-of-window spot record')
            if len(page) < limit:
                for row in page:
                    self.add(row)
                return
            if stop - start <= 1:
                raise ValueError('Cannot verify all records in one millisecond')
            mid = (start + stop) // 2
            await collect(start, mid)
            await collect(mid, stop)
            if any(self.data.get(key) != row for key, row in seen.items()):
                raise ValueError('Spot records changed during pagination')

        for begin in range(self.start, self.end, width):
            await collect(begin, min(begin + width, self.end))
        return self.report()

    def report(self, *, sort_by: str | None = None) -> Row:
        return {
            'kind': self.kind,
            'source': self.source,
            self.selector: self.symbol,
            'windowField': self.timestamp,
            'startMs': self.start,
            'endMs': self.end,
            'count': len(self.data),
            'data': sorted(
                self.data.values(),
                key=lambda r: epoch_ms(r.get(sort_by or self.timestamp)),
                reverse=True,
            ),
        }


class FillHistory(History):
    kind = 'fills'

    @staticmethod
    def _key(record: Row) -> tuple[str, str]:
        return text(record['ordId']), identifier(text(record['tradeId']))

    def report(self, *, sort_by: str | None = None) -> Row:
        units = {text(i['quantityUnit']) for i in self.data.values()}
        return super().report(sort_by=sort_by) | {
            'quantityUnit': next(iter(units), 'base') if len(units) <= 1 else None,
        }


class OrderHistory(History):
    kind = 'orders'

    @staticmethod
    def _key(record: Row) -> tuple[str, str]:
        if record.get('side') not in ('buy', 'sell') or record.get('state') in (None, 'unknown'):
            raise ValueError('Unknown spot order side or status')
        done = number(record.get('accFillSz'))
        size = number(record.get('sz'))
        if record.get('quantityUnit') == 'base' and done > size:
            raise ValueError('Executed more than the original spot order')
        return text(record['ordId']), ''


class Ledger(History):
    """Native account changes for one currency, never an inferred pair PnL."""

    kind = 'bills'
    selector = 'asset'

    @staticmethod
    def _key(record: Row) -> tuple[str, str]:
        return identifier(text(record['billId'])), ''

    def entry(
        self, item: Row, *, asset: str, key: str, value: str, kind: str, extra: str = ''
    ) -> None:
        currency = text(item.get(asset)).upper()
        text(item.get(kind))
        raw = text(item.get(value))
        number(raw[1:] if raw.startswith(('-', '+')) else raw)
        self.add(
            fields(item, f'{self.timestamp} {asset} {value} {kind} {extra}')
            | {
                'billId': reference(item, key),
                'asset': currency,
            }
        )

    def summary(self, scope: str, warning: str) -> Row:
        return self.report() | {'scope': scope, 'symbolCoverageVerified': False, 'warning': warning}
