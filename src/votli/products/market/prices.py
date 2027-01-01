"""Keep the price source and timestamp explicit. Never use a last trade as a substitute."""

import time

from votli.core import models as m
from votli.core.values import Row, epoch_ms, positive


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
