"""Signed symbol brackets. COIN-M caps use base amounts even for orders in contracts."""

from typing import TYPE_CHECKING

from votli.core.rest import decimal_string, one
from votli.core.values import number, positive
from votli.exchanges.binance import client as api


if TYPE_CHECKING:
    from votli.core.values import Row
    from votli.products.derivatives.models import Instrument


def parse(items: list[Row], *, inverse: bool) -> list[Row]:
    if not items:
        raise ValueError('Missing Binance brackets')
    result: list[Row] = []
    previous = 0
    for index, item in enumerate(items, 1):
        if type(item.get('bracket')) is not int or item['bracket'] != index:
            raise ValueError('Unexpected Binance bracket')
        # The published COIN-M schema spells this qtylFloor.
        if inverse and ('qtylFloor' in item) == ('qtyFloor' in item):
            raise ValueError('Ambiguous COIN-M floor')
        raw = item.get('qtylFloor', item.get('qtyFloor')) if inverse else item.get('notionalFloor')
        floor = decimal_string(raw)
        cap = decimal_string(item.get('qtyCap' if inverse else 'notionalCap'))
        low, high = number(floor), positive(cap)
        leverage = item.get('initialLeverage')
        rate = decimal_string(item.get('maintMarginRatio'))
        cumulative = decimal_string(item.get('cum'))
        positive(rate)
        number(cumulative)
        if high <= low or low != previous or type(leverage) is not int or leverage < 1:
            raise ValueError('Invalid Binance bracket limits')
        previous = high
        result.append(
            {
                'bracket': index,
                'floor': floor,
                'cap': cap,
                'initialLeverage': leverage,
                'maintMarginRatio': rate,
                'cum': cumulative,
            }
        )
    return result


async def brackets(spec: Instrument) -> Row:
    endpoint = api.CM_BRACKETS if spec.inverse else api.BRACKETS
    raw = await api.get(endpoint, api.credentials(), symbol=spec.symbol)
    entry = one(api.rows(raw, spec.symbol)) if isinstance(raw, list) else api.row(raw, spec.symbol)
    result: Row = {
        'instId': spec.symbol,
        'source': endpoint.path,
        'scope': 'account_symbol',
        'basis': 'base_quantity' if spec.inverse else 'notional',
        'tierUnit': spec.base if spec.inverse else spec.quote,
        'data': parse(api.rows(entry.get('brackets')), inverse=spec.inverse),
    }
    if 'notionalCoef' in entry:
        coefficient = decimal_string(entry['notionalCoef'])
        positive(coefficient)
        result['notionalCoef'] = coefficient
    return result
