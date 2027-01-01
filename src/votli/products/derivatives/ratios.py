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
) -> Row:
    if len({p['timestamp'] for p in data}) != len(data):
        raise ValueError('Repeated long/short observation')
    unit = 'position_size' if sample.endswith('positions') else 'accounts'
    return {
        'instId': spec.symbol,
        'baseUnit': spec.base,
        'quoteUnit': spec.quote,
        'source': source,
        'scope': scope,
        'sample': sample,
        'period': period,
        'cohort': cohort,
        **({'shareDenominator': 'cohort_' + unit} if data and 'longShare' in data[0] else {}),
        'ratioNumerator': 'long_' + unit,
        'ratioDenominator': 'short_' + unit,
        'data': data,
    }
