"""Native candles only. Preserve the exchange's volume unit and explicit finality."""

import re
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from itertools import pairwise
from typing import TYPE_CHECKING

from votli.core.values import Row, epoch_ms, positive
from votli.products.market import windows


if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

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


def advance(latest: dict[str, Row], symbol: str, bar: Row) -> bool:
    """Accept a native revision without reopening an already closed bar."""
    stamp = epoch_ms(bar['openTime'])
    previous = latest.get(symbol)
    if previous and (
        bar == previous
        or stamp < epoch_ms(previous['openTime'])
        or (stamp == previous['openTime'] and previous['closed'] and not bar['closed'])
    ):
        return False
    latest[symbol] = bar.copy()
    return True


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


def schedule(
    times: list[int], interval: str, fixed_ms: int | None, grid: Grid | None
) -> tuple[int, list[int], int]:
    if grid or (interval == '1M' and fixed_ms is None):
        grid = grid or Grid()
        indexes = [grid.bucket(t, interval) for t in times]
        if any(grid.opening(i, interval) != t for i, t in zip(indexes, times, strict=True)):
            raise ValueError('Unexpected native candle opening')
        return (
            grid.opening(indexes[0] - 1, interval),
            [grid.opening(i + 1, interval) for i in indexes],
            indexes[-1] - indexes[0] + 1 - len(times),
        )
    width = fixed_ms or width_ms(interval)
    if any((b - a) % width for a, b in pairwise(times)):
        raise ValueError('Inconsistent native candle spacing')
    return (
        times[0] - width,
        [t + width for t in times],
        (times[-1] - times[0]) // width + 1 - len(times),
    )


def series(
    req: m.GetCandles, data: list[Row], *, fixed_ms: int | None = None, grid: Grid | None = None
) -> Row:
    if len(data) > req.limit or len({v['openTime'] for v in data}) != len(data):
        raise ValueError('Too many or duplicate candles')
    data.sort(key=lambda r: epoch_ms(r['openTime']))
    details: Row = {}
    if req.window():
        times = [epoch_ms(i['openTime']) for i in data]
        adjacent = None
        missing = 0
        if times:
            previous, following, missing = schedule(times, req.interval, fixed_ms, grid)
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


@dataclass(frozen=True)
class Grid:
    """Venues that select a page by its opening boundaries instead of a row count."""

    # Monday is four days after the Unix epoch. Some venues use epoch weeks.
    week_offset_days: int = 4

    utc_offset_hours: int = 0
    page_days: int | None = None
    page_limit: int | None = None

    def offset(self, interval: str) -> int:
        week = self.week_offset_days * 86_400_000 if interval in ('1w', '7d') else 0
        return week - self.utc_offset_hours * 3_600_000

    def bucket(self, stamp: int, interval: str) -> int:
        local = stamp - self.offset(interval)
        return month_number(local) if interval == '1M' else local // width_ms(interval)

    def opening(self, index: int, interval: str) -> int:
        stamp = month_start(index) if interval == '1M' else index * width_ms(interval)
        return stamp + self.offset(interval)


async def fetch(
    req: m.GetCandles, read: Callable[[m.GetCandles], Awaitable[list[Row]]], grid: Grid | None
) -> Row:
    window = req.window()
    if grid is None or not window:
        return series(req, await read(req))
    interval = req.interval
    first = grid.bucket(window[0] - 1, interval) + 1
    limit = min(req.limit, grid.page_limit or req.limit)
    # Never report a future opening as a missing interval or a page to fetch.
    available_end = min(window[1], time.time_ns() // 1_000_000 + 1)
    stop = min(grid.bucket(available_end - 1, interval) + 1, first + limit)
    start = grid.opening(first, interval)
    if start >= available_end:
        return series(req, [])
    if grid.page_days:
        stop = min(stop, grid.bucket(start + grid.page_days * 86_400_000, interval))
    end = grid.opening(stop, interval)
    page = req.model_copy(update={'start_time': start, 'end_time': end, 'limit': stop - first})
    data = await read(page)
    result = series(req, data, grid=grid)
    if any(not start <= epoch_ms(item['openTime']) < end for item in data):
        raise ValueError('Unexpected native candle outside page')
    # The next page starts at a known bucket, even if this one had no trades.
    remaining = [{'startMs': end, 'endMs': available_end}] if end < available_end else []
    return result | {
        'remainingWindows': remaining,
        'possiblyTruncated': bool(remaining),
        'missingIntervals': stop - first - len(data),
    }


def base_turnover(items: list[Row]) -> list[Row]:
    """Inverse candles often report base turnover instead of quote turnover."""
    for item in items:
        item['baseVolume'] = item['quoteVolume']
        item['quoteVolume'] = None
    return items
