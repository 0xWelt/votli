"""Keep open interest in its native units and distinguish statistics from live readings."""

import time
from decimal import Decimal

from votli.cex.common import Row, number
from votli.cex.prices import epoch_ms


def amount(value: object) -> str:
    if isinstance(value, Decimal) and not -18 <= value.adjusted() <= 17:
        raise ValueError('Interest outside decimal range')
    return format(number(format(value, 'f') if isinstance(value, Decimal) else str(value)), 'f')


def observation(
    symbol: str,
    actual: object,
    quantity: object,
    timestamp: object,
    *,
    interval: str | None = None,
    scope: str = 'native',
    **other: object,
) -> Row:
    if actual != symbol:
        raise ValueError('Mismatched open interest symbol')
    return {
        'openInterest': amount(quantity),
        'scope': scope,
        'interval': interval,
        'timestamp': epoch_ms(timestamp) if timestamp is not None else None,
        'receivedAt': time.time_ns() // 1_000_000,
        **{key: amount(value) for key, value in other.items() if value is not None and value != ''},
    }
