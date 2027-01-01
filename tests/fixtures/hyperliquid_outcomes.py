from typing import TYPE_CHECKING


if TYPE_CHECKING:
    from votli.core.values import Row

PREFIX = '--venue hyperliquid --product prediction '
KEY = ' --symbol 95'
SIDE = KEY + ' --outcome 1'
ASSET = 100000951
COIN = '#951'
SPEC: Row = {
    'outcome': 95,
    'name': 'Recurring',
    'description': 'class:priceBinary|expiry:20270101-0600|underlying:BTC',
    'sideSpecs': [{'name': 'Yes'}, {'name': 'No'}],
    'quoteToken': 'USDC',
}
OTHER = SPEC | {'outcome': 98, 'name': 'Recurring Fallback'}
EVENT: Row = {
    'question': 5,
    'name': 'Example',
    'description': 'Test',
    'namedOutcomes': [95],
    'fallbackOutcome': 98,
    'settledNamedOutcomes': [],
}
META: Row = {'outcomes': [SPEC, OTHER], 'questions': [EVENT]}
