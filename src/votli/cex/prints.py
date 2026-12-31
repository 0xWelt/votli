"""Exchange public prints, independent of personal trade history."""

import re
from typing import TYPE_CHECKING

from votli.cex.book import decimal_text
from votli.cex.prices import epoch_ms


if TYPE_CHECKING:
    from votli import models as m
    from votli.cex.common import Row


def trade(
    req: m.GetRecentTrades,
    symbol: object,
    identifier: object,
    price: object,
    quantity: object,
    side: object,
    timestamp: object,
) -> Row:
    if symbol != req.symbol:
        raise ValueError('Unexpected trade symbol')
    if type(identifier) not in (int, str) or not re.fullmatch(
        r'[A-Za-z0-9_:-]{1,128}', str(identifier)
    ):
        raise ValueError('Invalid trade identifier')
    if not isinstance(side, str) or side.lower() not in ('buy', 'sell'):
        raise ValueError('Invalid taker side')
    return {
        'tradeId': str(identifier),
        'price': decimal_text(price),
        'quantity': decimal_text(quantity),
        'takerSide': side.lower(),
        'timestamp': epoch_ms(timestamp),
    }


def report(req: m.GetRecentTrades, data: list[Row]) -> Row:
    if len(data) > req.limit or len({r['tradeId'] for r in data}) != len(data):
        raise ValueError('Unexpected number of trades or duplicate trade IDs')
    return {
        'action': req.operation,
        'instId': req.symbol,
        'limit': req.limit,
        'data': sorted(data, key=lambda x: epoch_ms(x['timestamp']), reverse=True),
    }
