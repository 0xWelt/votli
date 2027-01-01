"""Shared reporting for orders created in a frozen, half-open UTC window."""

import time
from typing import TYPE_CHECKING

from votli.core import models as m
from votli.core.values import epoch_ms
from votli.products.receipts import trade_prefix


if TYPE_CHECKING:
    from votli.core.values import Row


def recent() -> tuple[int, int]:
    end = time.time_ns() // 1_000_000
    return end - 7 * 86_400_000, end


def selected(req: m.Archive) -> tuple[int, int]:
    if isinstance(req, m.WindowedArchive) and (window := req.window()):
        return window
    return recent()


def lookups(
    venue: str, symbol: str, ids: list[str], *, product: str = 'usdt_perpetual'
) -> list[str]:
    """Link validated native order IDs to reads. A trigger is not execution evidence."""
    prefix = trade_prefix(venue, product)
    return [f'{prefix} get-order --symbol {symbol} --order-id {oid}' for oid in ids]


def report(
    symbol: str,
    data: list[Row],
    window: tuple[int, int],
    *,
    source: str,
    scope: str,
    warning: str,
    kind: str = 'orders',
) -> Row:
    start, end = window
    for row in data:
        created = epoch_ms(row.get('cTime'))
        if not start <= created < end or epoch_ms(row.get('uTime')) < created:
            raise ValueError('Unexpected order history timestamp')
    return {
        'action': 'history',
        'instId': symbol,
        'kind': kind,
        'scope': scope,
        'source': source,
        'startMs': start,
        'endMs': end,
        'count': len(data),
        'data': sorted(data, key=lambda item: int(str(item['cTime'])), reverse=True),
        'warning': warning,
    }
