"""Validate a single native depth snapshot without rounding, aggregating or filling gaps."""

import time
from decimal import Decimal
from typing import TYPE_CHECKING

from votli.core.values import Row, epoch_ms, number, positive


if TYPE_CHECKING:
    from votli.core import models as m


def decimal_text(value: object) -> str:
    if isinstance(value, Decimal) and not -18 <= value.adjusted() <= 17:
        raise ValueError('Quantity or price outside decimal range')
    return format(positive(format(value, 'f') if isinstance(value, Decimal) else str(value)), 'f')


def levels(raw: object, limit: int, *, bid: bool) -> list[Row]:
    if not isinstance(raw, list) or len(raw) > limit:
        raise ValueError('Invalid number of book levels')
    result: list[Row] = []
    previous = None
    for pair in raw:
        if not isinstance(pair, list) or len(pair) < 2:
            raise ValueError('Missing price or quantity')
        price, size = (decimal_text(v) for v in pair[:2])
        current = Decimal(price)
        if previous is not None and (current >= previous if bid else current <= previous):
            raise ValueError('Unordered or duplicate book levels')
        previous = current
        result.append({'price': price, 'quantity': size})
    return result


def merge_levels(previous: object, updates: object, depth: int, *, bid: bool) -> list[list[str]]:
    """Apply absolute quantities, with zero deleting a level. Keep decimal spelling."""
    if not isinstance(updates, list) or not isinstance(previous, list) or len(updates) > depth * 2:
        raise ValueError('Invalid depth frame')
    side = {Decimal(price): [price, size] for price, size in previous}
    touched: set[Decimal] = set()
    for level in updates:
        if not isinstance(level, list) or len(level) < 2:
            raise ValueError('Invalid depth level')
        price, quantity = level[:2]
        key = positive(price)
        if key in touched:
            raise ValueError('Duplicate price level')
        touched.add(key)
        if number(quantity):
            side[key] = [price, quantity]
        else:
            side.pop(key, None)
    return [side[key] for key in sorted(side, reverse=bid)[:depth]]


def snapshot(
    req: m.GetOrderBook, bids: object, asks: object, stamp: object, sequence: object = None
) -> Row:
    buy = levels(bids, req.limit, bid=True)
    sell = levels(asks, req.limit, bid=False)
    if sequence is not None and not (str(sequence).isascii() and str(sequence).isdigit()):
        raise ValueError('Malformed book sequence')
    result: Row = {
        'action': req.operation,
        'instId': req.symbol,
        'bids': buy,
        'asks': sell,
        'limit': req.limit,
        'timestamp': epoch_ms(stamp) if stamp is not None else None,
        'receivedAt': time.time_ns() // 1_000_000,
        'sequence': str(sequence) if sequence is not None else None,
    }
    if not buy or not sell:
        result['warning'] = 'Incomplete book. One or both sides are empty.'
    elif positive(buy[0]['price']) >= positive(sell[0]['price']):
        result['warning'] = 'Locked or crossed book. Check market status.'
    return result
