"""Published long/short series. Preserve populations, denominators and native periods."""

from typing import TYPE_CHECKING

from votli.core.rest import decimal_string
from votli.core.values import Row, epoch_ms, number


if TYPE_CHECKING:
    from votli.products.derivatives import models as dm


def point(timestamp: object, ratio: object) -> Row:
    value = decimal_string(ratio)
    number(value)
    return {'timestamp': epoch_ms(timestamp), 'longShortRatio': value}


def shares(long: object, short: object) -> Row:
    values = decimal_string(long), decimal_string(short)
    if any(number(v) > 1 for v in values):
        raise ValueError('Invalid long or short share')
    return {'longShare': values[0], 'shortShare': values[1]}


def report(
    spec: dm.Instrument,
    sample: str,
    period: str,
    data: list[Row],
    *,
    source: str,
    cohort: str,
    scope: str = 'symbol',
    shares_only: bool = False,
    latest: int | None = None,
) -> Row:
    if len({p['timestamp'] for p in data}) != len(data):
        raise ValueError('Repeated long/short observation')
    unit = 'position_size' if sample.endswith('positions') else 'accounts'
    result: Row = {
        'instId': spec.symbol,
        'baseUnit': spec.base,
        'quoteUnit': spec.quote,
        'source': source,
        'scope': scope,
        'sample': sample,
        'period': period,
        'cohort': cohort,
        'data': data,
    }
    if latest is not None:
        result['sourceCount'] = len(data)
        result['data'] = sorted(data, key=lambda v: epoch_ms(v['timestamp']))[-latest:]
    if shares_only or (data and 'longShare' in data[0]):
        result['shareDenominator'] = 'cohort_' + unit
    if not shares_only:
        result.update(ratioNumerator='long_' + unit, ratioDenominator='short_' + unit)
    return result
