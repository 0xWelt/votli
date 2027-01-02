"""Kalshi Predictions snapshots and signed contract deltas in YES-leg prices."""

from dataclasses import dataclass, replace
from typing import TYPE_CHECKING

from votli.core.rest import row, text
from votli.core.values import epoch_ms, number, positive


if TYPE_CHECKING:
    from decimal import Decimal

    from votli.core.values import Row


CHANNEL = 'orderbook_delta'
type Ladder = dict[Decimal, Decimal]


def index(value: object) -> int:
    if type(value) is not int or value < 0:
        raise ValueError('Invalid Kalshi order book counter')
    return value


def price(value: object) -> Decimal:
    result = positive(value)
    if result >= 1:
        raise ValueError('Invalid outcome price')
    return result


def ladder(raw: object) -> Ladder:
    if not isinstance(raw, list):
        raise TypeError('Invalid Kalshi book')
    result: Ladder = {}
    for pair in raw:
        if not isinstance(pair, list) or len(pair) != 2:
            raise ValueError('Invalid Kalshi price level')
        p = price(pair[0])
        if p in result:
            raise ValueError('Duplicate Kalshi level')
        result[p] = positive(pair[1])
    return result


def levels(side: Ladder, limit: int, *, bid: bool) -> list[Row]:
    return [
        {'price': format(p, 'f'), 'quantity': format(side[p], 'f')}
        for p in sorted(side, reverse=bid)[:limit]
    ]


@dataclass(frozen=True)
class Book:
    market_id: str
    sequence: int
    clock: int
    snapshot_clock: int
    bids: Ladder
    asks: Ladder
    timestamp: int | None = None

    def report(self, symbol: str, limit: int) -> Row:
        result: Row = {
            'type': 'book',
            'instId': symbol,
            'marketId': self.market_id,
            'sequence': str(self.sequence),
            'clock': self.clock,
            'timestamp': self.timestamp,
            'priceBasis': 'YES',
            'priceUnit': 'USD',
            'quantityUnit': 'contract',
            'bids': levels(self.bids, limit, bid=True),
            'asks': levels(self.asks, limit, bid=False),
            'limit': limit,
        }
        if not self.bids or not self.asks:
            result['warning'] = 'One or both sides are empty.'
        elif max(self.bids) >= min(self.asks):
            result['warning'] = 'Locked or crossed book.'
        return result

    def change(self, data: Row, seq: int, clock: int) -> Book:
        key = text(data.get('market_id'))
        if (
            (self.market_id and key != self.market_id)
            or clock <= self.snapshot_clock
            or clock < self.clock
        ):
            raise ValueError('Stale or unrelated Kalshi delta')
        side = data.get('side')
        if side not in ('yes', 'no'):
            raise ValueError('Unknown Kalshi side')
        bid = side == 'yes'
        values = (self.bids if bid else self.asks).copy()
        p = price(data.get('price_dollars'))
        raw = text(data.get('delta_fp'))
        delta = number(raw.removeprefix('-'))
        new = values.get(p, 0) + (-delta if raw.startswith('-') else delta)
        if new < 0:
            raise ValueError('Negative remaining quantity')
        if new:
            values[p] = new
        else:
            values.pop(p, None)
        stamp = data.get('ts_ms')
        return replace(
            self,
            market_id=key,
            sequence=seq,
            clock=clock,
            bids=values if bid else self.bids,
            asks=self.asks if bid else values,
            timestamp=epoch_ms(stamp) if stamp is not None else None,
        )


def update(old: Row | None, data: Row) -> Row | None:
    # seq spans every market on a sid. clock is market-specific and may repeat.
    seq = index(data['sequence'])
    if old is not None:
        last = index(old['sequence'])
        if seq <= last:
            return None
        if seq != last + 1:
            raise ValueError('Missing Kalshi book update')
    books = row(old['books']).copy() if old else {}
    symbol = text(data.get('market_ticker'))
    clock = index(data.get('clock'))
    if data['type'] == 'orderbook_snapshot':
        market = data.get('market_id')
        if not isinstance(market, str) or (clock and not market):
            raise ValueError('Missing market identifier')
        current = Book(
            market,
            seq,
            clock,
            clock,
            ladder(data.get('yes_dollars_fp', [])),
            ladder(data.get('no_dollars_fp', [])),
        )
    else:
        previous = books.get(symbol)
        if not isinstance(previous, Book):
            raise ValueError('No current Kalshi snapshot')
        current = previous.change(data, seq, clock)
    books[symbol] = current
    return {'sequence': seq, 'books': books, 'changed': symbol}
