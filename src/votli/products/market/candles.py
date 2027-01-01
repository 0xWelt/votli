"""Native candles only. Preserve the exchange's volume unit and explicit finality."""

import re
import time
from datetime import UTC, datetime
from itertools import pairwise
from typing import TYPE_CHECKING

from votli.core.values import Row, epoch_ms, positive
from votli.products.market import windows


if TYPE_CHECKING:
    from votli.core import models as m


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


def width_ms(interval: str) -> int:
    return (
        int(interval[:-1])
        * {'m': 60_000, 'h': 3_600_000, 'd': 86_400_000, 'w': 604_800_000}[interval[-1]]
    )


def month_number(stamp: int) -> int:
    date = datetime.fromtimestamp(stamp // 1000, UTC)
    return 12 * date.year + date.month - 1


def month_start(month: int) -> int:
    year, index = divmod(month, 12)
    return int(datetime(year, index + 1, 1, tzinfo=UTC).timestamp()) * 1000


def schedule(times: list[int], interval: str, fixed_ms: int | None) -> tuple[int, list[int], int]:
    if interval == '1M' and fixed_ms is None:
        months = [month_number(t) for t in times]
        if any(month_start(month) != stamp for month, stamp in zip(months, times, strict=True)):
            raise ValueError('Expected a UTC calendar month opening')
        return (
            month_start(months[0] - 1),
            [month_start(month + 1) for month in months],
            months[-1] - months[0] + 1 - len(months),
        )
    width = fixed_ms or width_ms(interval)
    if any((b - a) % width for a, b in pairwise(times)):
        raise ValueError('Inconsistent native candle spacing')
    return (
        times[0] - width,
        [t + width for t in times],
        (times[-1] - times[0]) // width + 1 - len(times),
    )


def series(req: m.GetCandles, data: list[Row], *, fixed_ms: int | None = None) -> Row:
    if len(data) > req.limit or len({v['openTime'] for v in data}) != len(data):
        raise ValueError('Too many or duplicate candles')
    data.sort(key=lambda r: epoch_ms(r['openTime']))
    details: Row = {}
    if req.window():
        times = [epoch_ms(i['openTime']) for i in data]
        adjacent = None
        missing = 0
        if times:
            previous, following, missing = schedule(times, req.interval, fixed_ms)
            adjacent = previous, following[-1]
            now = time.time_ns() // 1_000_000
            for item, end in zip(data, following, strict=True):
                item['intervalElapsed'] = end <= now
        details = windows.page(req, times, limit=req.limit, adjacent=adjacent)
        details['includesOpenCandle'] = any(
            not i['intervalElapsed'] or i['closed'] is False for i in data
        )
        details['missingIntervals'] = missing
    return {
        **details,
        'action': req.operation,
        'instId': req.symbol,
        'interval': req.interval,
        'quoteUnit': 'USDT',
        'data': data,
    }


def base_turnover(items: list[Row]) -> list[Row]:
    """Inverse candles often report base turnover instead of quote turnover."""
    for item in items:
        item['baseVolume'] = item['quoteVolume']
        item['quoteVolume'] = None
    return items
