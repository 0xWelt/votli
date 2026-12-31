"""Shared reporting for orders created in a frozen, half-open UTC window."""

import time
from typing import TYPE_CHECKING

from votli.cex.prices import epoch_ms


if TYPE_CHECKING:
    from votli.cex.common import Row


def recent() -> tuple[int, int]:
    end = time.time_ns() // 1_000_000
    return end - 7 * 86_400_000, end


def report(
    symbol: str,
    data: list[Row],
    window: tuple[int, int],
    *,
    source: str,
    scope: str,
    warning: str,
) -> Row:
    start, end = window
    for row in data:
        created = epoch_ms(row.get('cTime'))
        if not start <= created < end or epoch_ms(row.get('uTime')) < created:
            raise ValueError('Unexpected order history timestamp')
    return {
        'action': 'history',
        'instId': symbol,
        'kind': 'orders',
        'scope': scope,
        'source': source,
        'startMs': start,
        'endMs': end,
        'count': len(data),
        'data': sorted(data, key=lambda item: int(str(item['cTime'])), reverse=True),
        'warning': warning,
    }
