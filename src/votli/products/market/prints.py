"""Exchange public prints, independent of personal trade history."""

import re
from collections import OrderedDict
from typing import TYPE_CHECKING

from votli.core.rest import text
from votli.core.values import epoch_ms
from votli.products.market.book import decimal_text


if TYPE_CHECKING:
    from votli.core import models as m
    from votli.core.values import Row


class RecentIds:
    """Limit replay suppression to the last 4096 IDs of a single subscription."""

    def __init__(self):
        self.ids: OrderedDict[str, None] = OrderedDict()

    def duplicate(self, item: Row) -> bool:
        identifier = text(item['tradeId'])
        if identifier in self.ids:
            return True
        self.ids[identifier] = None
        if len(self.ids) > 4096:
            self.ids.popitem(last=False)
        return False


def trade(
    req: m.GetRecentTrades,
    symbol: object,
    identifier: object,
    price: object,
    quantity: object,
    side: object,
    timestamp: object,
    *,
    allow_missing_id: bool = False,
) -> Row:
    if symbol != req.symbol:
        raise ValueError('Unexpected trade symbol')
    if not (allow_missing_id and identifier is None) and (
        type(identifier) not in (int, str)
        or not re.fullmatch(r'[A-Za-z0-9_:-]{1,128}', str(identifier))
    ):
        raise ValueError('Invalid trade identifier')
    if not isinstance(side, str) or side.lower() not in ('buy', 'sell'):
        raise ValueError('Invalid taker side')
    return {
        'tradeId': str(identifier) if identifier is not None else None,
        'price': decimal_text(price),
        'quantity': decimal_text(quantity),
        'takerSide': side.lower(),
        'timestamp': epoch_ms(timestamp),
    }


def report(req: m.GetRecentTrades, data: list[Row]) -> Row:
    ids = [r['tradeId'] for r in data if r['tradeId'] is not None]
    if len(data) > req.limit or len(set(ids)) != len(ids):
        raise ValueError('Unexpected number of trades or duplicate trade IDs')
    return {
        'action': req.operation,
        'instId': req.symbol,
        'limit': req.limit,
        'data': sorted(data, key=lambda x: epoch_ms(x['timestamp']), reverse=True),
    }
