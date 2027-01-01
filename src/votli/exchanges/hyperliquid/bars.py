"""Native HyperCore interval data. Times on the wire include both end buckets."""

import time
from typing import TYPE_CHECKING

from votli.core.rest import rows, text
from votli.core.values import Row, epoch_ms, number
from votli.exchanges.hyperliquid import market
from votli.exchanges.hyperliquid.client import info
from votli.products.market import candles, funding


if TYPE_CHECKING:
    from votli.core import models as m


CANDLE_LIMIT = 5000
FUNDING_PAGE = 500
HOUR = 3_600_000
DAY = 24 * HOUR
# The exchange's 1M bucket spans 30 days and is distinct from 1m.
INTERVALS = {
    **{f'{i}m': i * 60_000 for i in (1, 3, 5, 15, 30)},
    **{f'{i}h': i * HOUR for i in (1, 2, 4, 8, 12)},
    '1d': DAY,
    '3d': 3 * DAY,
    '1w': 7 * DAY,
    '1M': 30 * DAY,
}


async def instrument(symbol: str, *, cash: bool) -> market.Instrument:
    spec = market.resolve(await market.instruments(cash=cash), symbol)
    if spec.delisted:
        raise ValueError('Market is delisted')
    return spec


def bar(item: Row, req: m.GetCandles, start: int, now: int) -> Row:
    opening = epoch_ms(item.get('t'))
    closing = epoch_ms(item.get('T'))
    width = INTERVALS[req.interval]
    if (
        item.get('s') != req.symbol
        or item.get('i') != req.interval
        or not start <= opening <= now
        or opening % width
        or closing != opening + width - 1
    ):
        raise ValueError('Unexpected Hyperliquid candle identity or bounds')
    record = candles.candle(
        [opening, *(item.get(k) for k in ('o', 'h', 'l', 'c', 'v'))], quote_at=None
    )
    # T is a scheduled close time. HyperCore does not publish a confirmation flag.
    return record | {
        'closeTime': closing,
        'intervalElapsed': closing < now,
        'tradeCount': market.uint(item.get('n')),
    }


async def snapshot(req: m.GetCandles, *, cash: bool) -> Row:
    spec = await instrument(req.symbol, cash=cash)
    now = time.time_ns() // 1_000_000
    width = INTERVALS[req.interval]
    window = req.window()
    lower, upper = window or (max(0, (now // width - req.limit + 1) * width), now + 1)
    # HyperCore rounds down both bounds. Query only openings in this page.
    start = -(-lower // width) * width
    end = min(upper, start + width * req.limit, now + 1)
    data = []
    if start < end:
        query = {
            'coin': spec.symbol,
            'interval': req.interval,
            'startTime': start,
            'endTime': end - 1,
        }
        raw = rows(await info('candleSnapshot', req=query))
        data = [bar(item, req, start, now) for item in raw]
        if any(epoch_ms(item['openTime']) >= end for item in data):
            raise ValueError('Unexpected candle after last requested opening')
    result = candles.series(req, data, fixed_ms=width)
    if window:
        remaining = [{'startMs': end, 'endMs': upper}] if end < min(upper, now + 1) else []
        result.update(remainingWindows=remaining, possiblyTruncated=bool(remaining))
    return result | {
        'source': 'candleSnapshot',
        'baseUnit': spec.base,
        'quoteUnit': spec.quote,
        'volumeUnit': 'base',
        'assetId': spec.asset_id,
        'startMs': lower,
        'endMs': upper,
        'count': len(data),
        'includesOpenCandle': any(not i['intervalElapsed'] for i in data),
        'missingIntervals': max(0, (end - 1) // width - start // width + 1) - len(data),
        'retentionLimit': CANDLE_LIMIT,
    }


async def rates(req: m.GetFundingRateHistory) -> Row:
    spec = await instrument(req.symbol, cash=False)
    now = time.time_ns() // 1_000_000
    # Include one earlier hour in case this hour has not settled yet.
    window = req.window()
    start, end = window or ((now // HOUR - req.limit) * HOUR, now + 1)
    cursor = start
    data: list[Row] = []
    previous = start // HOUR - 1
    while cursor < end:
        page = rows(
            await info('fundingHistory', coin=spec.symbol, startTime=cursor, endTime=end - 1)
        )
        if len(page) > FUNDING_PAGE:
            raise ValueError('Unexpected Hyperliquid funding page size')
        for item in page:
            stamp = epoch_ms(item.get('time'))
            if (
                item.get('coin') != req.symbol
                or not cursor <= stamp < end
                or stamp // HOUR <= previous
            ):
                raise ValueError('Unexpected or repeated hourly settlement')
            premium = text(item.get('premium'))
            number(premium.removeprefix('-'))
            data.append(
                funding.entry(item.get('fundingRate'), stamp, 'fundingRate') | {'premium': premium}
            )
            previous = stamp // HOUR
            cursor = stamp + 1
        if window or len(page) < FUNDING_PAGE:
            break
    selected = data[: req.limit] if window else data[-req.limit :]
    span = 0
    if selected:
        first = epoch_ms(selected[0]['fundingTime']) // HOUR
        span = epoch_ms(selected[-1]['fundingTime']) // HOUR - first + 1
    return funding.report(req, selected, origin='oldest') | {
        'source': 'fundingHistory',
        'assetId': spec.asset_id,
        'intervalMs': HOUR,
        'startMs': start,
        'endMs': end,
        'missingIntervals': (span if window else max(span, req.limit)) - len(selected),
    }
