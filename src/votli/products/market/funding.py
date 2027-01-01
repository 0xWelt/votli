"""Preserve venue rate semantics. Only history entries describe past settlements."""

from votli.core import models as m
from votli.core.rest import text
from votli.core.values import Row, epoch_ms, number


def entry(rate: object, stamp: object, field: str, *, kind: str = 'settled') -> Row:
    value = text(rate)
    number(value.removeprefix('-'))
    return {
        'rate': value,
        'sourceField': field,
        'kind': kind,
        'fundingTime' if kind == 'settled' else 'nextFundingTime': epoch_ms(stamp),
    }


def report(req: m.GetFundingRate | m.GetFundingRateHistory, items: list[Row]) -> Row:
    if isinstance(req, m.GetFundingRateHistory):
        if len(items) > req.limit or len({i['fundingTime'] for i in items}) != len(items):
            raise ValueError('Unexpected funding history count or duplicate time')
        items.sort(key=lambda i: str(i['fundingTime']))
    elif len(items) != 1:
        raise ValueError('Expected the latest venue rate')
    return {'action': req.operation, 'instId': req.symbol, 'count': len(items), 'data': items}
