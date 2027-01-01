"""Kalshi YES quotes and transactions with inclusive end-of-period timestamps."""

from typing import TYPE_CHECKING, Literal, Self

from pydantic import Field, model_validator

from votli.core import models as m
from votli.core.rest import row, rows, text
from votli.core.values import Row, number, positive
from votli.exchanges.kalshi import market
from votli.exchanges.kalshi.client import get, ticker


if TYPE_CHECKING:
    from decimal import Decimal


PERIODS = (1, 60, 1440)
MAX_SPAN = 5000


class GetCandles(m.Symbol):
    """Read one live or archived market by candle end time, including both bounds."""

    source: Literal['live', 'historical'] = 'live'
    start_ts: int = Field(ge=0, le=253402300799, description='Earliest period end in Unix seconds')
    end_ts: int = Field(ge=0, le=253402300799, description='Latest period end in Unix seconds')
    period_interval: int = Field(description='Minutes per candle (1, 60 or 1440)')

    @model_validator(mode='after')
    def interval(self) -> Self:
        ticker(self.symbol)
        if (
            self.period_interval not in PERIODS
            or not 0 <= self.end_ts - self.start_ts <= self.period_interval * 60 * MAX_SPAN
        ):
            raise ValueError('Expected a supported interval spanning at most 5,000 periods')
        return self


def distribution(raw: object, suffix: str, notional: Decimal, *, trade: bool = False) -> Row:
    item = row(raw)
    result: Row = {}
    keys = ('open', 'high', 'low', 'close')
    for key in (*keys, 'mean', 'previous') if trade else keys:
        value = item.get(key + suffix)
        if value is None and trade:
            continue
        if number(value) > notional:
            raise ValueError('Out-of-range YES price')
        result[key] = value
    if any(k in result for k in keys):
        low, high = number(result.get('low')), number(result.get('high'))
        if not (
            low <= number(result.get('open')) <= high and low <= number(result.get('close')) <= high
        ):
            raise ValueError('Invalid Kalshi high or low')
    return result


def candle(item: Row, notional: Decimal, *, historical: bool) -> Row:
    suffix = '' if historical else '_dollars'
    volume = text(item.get('volume' if historical else 'volume_fp'))
    interest = text(item.get('open_interest' if historical else 'open_interest_fp'))
    number(interest)
    prices = distribution(item.get('price'), suffix, notional, trade=True)
    if number(volume) and 'close' not in prices:
        raise ValueError('Missing traded prices')
    return {
        'yesBid': distribution(item.get('yes_bid'), suffix, notional),
        'yesAsk': distribution(item.get('yes_ask'), suffix, notional),
        'price': prices,
        'volume': volume,
        'openInterest': interest,
    }


async def history(req: GetCandles) -> Row:
    historical = req.source == 'historical'
    spec = await market.resolve(req.symbol, historical=historical)
    event = ticker(spec.get('event_ticker'))
    notional = positive(spec.get('notional_value_dollars'))
    source = '/historical'
    series = None
    if not historical:
        parent = row((await get('/events/' + event)).get('event'))
        series = ticker(parent.get('series_ticker'))
        if parent.get('event_ticker') != event:
            raise ValueError('Unexpected Kalshi event')
        source = '/series/' + series
    path = source + '/markets/' + req.symbol + '/candlesticks'
    raw = await get(
        path, start_ts=req.start_ts, end_ts=req.end_ts, period_interval=req.period_interval
    )
    if raw.get('ticker') != req.symbol:
        raise ValueError('Wrong Kalshi candlestick market')
    data: list[Row] = []
    previous = req.start_ts - 1
    for item in rows(raw.get('candlesticks')):
        end = item.get('end_period_ts')
        if type(end) is not int or not previous < end <= req.end_ts:
            raise ValueError('Invalid Kalshi period end')
        data.append({'endPeriodTs': end, **candle(item, notional, historical=historical)})
        previous = end
    if len(data) > MAX_SPAN + 1:
        raise ValueError('Oversized candlestick result')
    return {
        'instId': req.symbol,
        'eventId': event,
        'series': series,
        'source': req.source,
        'periodInterval': req.period_interval,
        'intervalUnit': 'minute',
        'timestampUnit': 's',
        'startTs': req.start_ts,
        'endTs': req.end_ts,
        'timeBasis': 'period_end_inclusive',
        'priceBasis': 'YES',
        'priceUnit': 'USD',
        'quantityUnit': 'contract',
        'count': len(data),
        'data': data,
    }
