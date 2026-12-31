"""Keep the price source and timestamp explicit. Never use a last trade as a substitute."""

import time

from votli import models as m
from votli.cex.common import Row, positive


def epoch_ms(value: object) -> int:
    raw = str(value)
    if len(raw) != 13 or not raw.isascii() or not raw.isdigit():
        raise ValueError('Expected an exchange timestamp in milliseconds')
    return int(raw)


def reference_price(req: m.GetIndexPrice | m.GetMarkPrice, price: object, stamp: object) -> Row:
    return {
        'action': req.operation,
        'instId': req.symbol,
        'data': [
            {
                'symbol': req.symbol,
                'source': 'index' if isinstance(req, m.GetIndexPrice) else 'mark',
                'price': format(positive(price), 'f'),
                'timestamp': epoch_ms(stamp) if stamp is not None else None,
                'receivedAt': time.time_ns() // 1_000_000,
            }
        ],
    }
