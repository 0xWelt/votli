"""Native candles only. Preserve the exchange's volume unit and explicit finality."""

import re
from typing import TYPE_CHECKING

from votli.cex.common import Row, positive
from votli.cex.prices import epoch_ms


if TYPE_CHECKING:
    from votli import models as m


def volume(value: object) -> str:
    # Aggregated fills can have more decimal places than a single order.
    if not isinstance(value, str) or not re.fullmatch(r'[0-9]{1,36}(?:\.[0-9]{1,36})?', value):
        raise ValueError('Invalid native candle volume')
    return value


def candle(values: object, *, quote_at: int | None = 6, confirm: bool = False) -> Row:
    if not isinstance(values, list) or len(values) <= (5 if quote_at is None else quote_at):
        raise ValueError('Missing candle values')
    stamp = epoch_ms(values[0])
    opening, high, low, close = (positive(v) for v in values[1:5])
    if not (low <= opening <= high and low <= close <= high):
        raise ValueError('Inconsistent high or low')
    if confirm and (len(values) < 9 or values[8] not in ('0', '1')):
        raise ValueError('Missing candle confirmation')
    return {
        'openTime': stamp,
        'open': values[1],
        'high': values[2],
        'low': values[3],
        'close': values[4],
        'volume': volume(values[5]),
        'quoteVolume': volume(values[quote_at]) if quote_at is not None else None,
        'closed': values[8] == '1' if confirm else None,
    }


def arrays(data: object, *, quote_at: int = 6, confirm: bool = False) -> list[Row]:
    if type(data) is not list:
        raise ValueError('Expected candle list')
    return [candle(v, quote_at=quote_at, confirm=confirm) for v in data]


def series(req: m.GetCandles, data: list[Row]) -> Row:
    if len(data) > req.limit or len({v['openTime'] for v in data}) != len(data):
        raise ValueError('Too many or duplicate candles')
    return {
        'action': req.operation,
        'instId': req.symbol,
        'interval': req.interval,
        'quoteUnit': 'USDT',
        'data': sorted(data, key=lambda r: str(r['openTime'])),
    }


def base_turnover(items: list[Row]) -> list[Row]:
    """Inverse candles often report base turnover instead of quote turnover."""
    for item in items:
        item['baseVolume'] = item['quoteVolume']
        item['quoteVolume'] = None
    return items
