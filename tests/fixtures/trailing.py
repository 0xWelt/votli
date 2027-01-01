import time

from tests.fixtures import bybit as by
from tests.fixtures import triggers as tr
from tests.fixtures.binance import product, quote
from tests.fixtures.public import SYMBOLS
from tests.helpers import ID, PRODUCT


def command(venue: str) -> str:
    flags = {
        'okx': '--callback-pct 1.25 --quantity 1',
        'binance': '--callback-pct 1.25 --quantity 0.002 --unit base --trigger-type mark',
        'bitget': '--callback-pct 1.25 --quantity 0.002 --unit base',
        'bybit': '--callback-distance 500 --full-position',
        'gate': '--quantity 1 --callback-pct 1',
    }
    activation = '95' if venue == 'okx' else '95000'
    return f'--venue {venue} trade place-trailing-stop --symbol {SYMBOLS[venue]} --margin-mode cross --position-side short --activation-price {activation} {flags[venue]}'


def quotes(venue: str) -> list[object]:
    if venue == 'binance':
        return [
            {'symbols': [product(orderTypes=['LIMIT', 'MARKET', 'TRAILING_STOP_MARKET'])]},
            quote(markPrice='100000'),
        ]
    if venue == 'okx':
        return [
            {'code': '0', 'data': [PRODUCT]},
            {
                'code': '0',
                'data': [{'instId': ID, 'last': '100', 'ts': str(time.time_ns() // 1_000_000)}],
            },
        ]
    return tr.quotes(venue)


def prepare(venue: str, existing: str = '0') -> list[object]:
    items = tr.prepare(venue, close=True)
    if venue == 'bybit':
        items[-1] = by.page(by.POSITION | {'trailingStop': existing})
    return items
