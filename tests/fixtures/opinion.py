from typing import TYPE_CHECKING

from tests.rest_helpers import Wire


if TYPE_CHECKING:
    import pytest

    from votli.core.values import Row

PREFIX = '--venue opinion --product prediction '
MARKET = PREFIX + 'market '
KEY = ' --symbol 23'
TOKEN = str(2**253 + 1)
OUTCOME = ' --outcome ' + TOKEN
CONDITION = 'cd' * 32
QUESTION = 'ef' * 32
QUOTE = '0x' + '12' * 20
RECORD: Row = {
    'marketId': 23,
    'marketType': 0,
    'marketTitle': 'Winter?',
    'status': 2,
    'statusEnum': 'Activated',
    'yesLabel': 'Cold',
    'noLabel': 'Warm',
    'yesTokenId': TOKEN,
    'noTokenId': '42',
    'conditionId': CONDITION,
    'questionId': QUESTION,
    'quoteToken': QUOTE,
    'chainId': '56',
    'rules': 'Winter in Celsius.',
    'cutoffAt': 0,
    'resolvedAt': 0,
    'resultTokenId': '',
}


def connect(monkeypatch: pytest.MonkeyPatch) -> Wire:
    return Wire(monkeypatch, 'opinion', 'openapi.opinion.trade')


def ok(data: Row) -> Row:
    return {'errno': 0, 'errmsg': '', 'result': data}


def detail(data: Row = RECORD) -> Row:
    return ok({'data': data})


TRADE = PREFIX + 'trade '
SIGNER = '0x' + 'ab' * 20
MAKER = '0x' + '34' * 20
REF = 'l0123456-1234-0012'
COIN: Row = {
    'quoteToken': QUOTE,
    'tokenDecimals': 18,
    'availableBalance': '8.000000000000000001',
    'totalBalance': '9.000000000000000001',
    'frozenBalance': '1',
    'personal': 'private',
}
BALANCE: Row = {
    'chainId': '56',
    'walletAddress': SIGNER,
    'multiSignAddress': MAKER,
    'balances': [COIN],
    'apiKey': 'fake-key',
}
COMMON: Row = {
    'marketId': 23,
    'outcomeSide': 1,
    'outcomeSideEnum': 'Yes',
    'outcome': 'Cold',
    'quoteToken': QUOTE,
    'signature': 'private',
}
POSITION: Row = COMMON | {
    'sharesOwned': '50',
    'sharesFrozen': '5',
    'conditionId': CONDITION,
    'tokenId': TOKEN,
    'claimStatus': 1,
}
FILL: Row = COMMON | {
    'tradeNo': 'f-27',
    'status': 2,
    'statusEnum': 'Filled',
    'price': '0.2',
    'shares': '5',
    'amount': '1',
    'feeFormatted': '0.001',
    'chainId': '56',
    'side': 'BUY',
}
ORDER: Row = COMMON | {
    'orderId': REF,
    'status': 1,
    'statusEnum': 'Pending',
    'side': 1,
    'sideEnum': 'Buy',
    'tradingMethod': 2,
    'tradingMethodEnum': 'Limit',
    'postOnly': False,
    'price': '0.2',
    'orderShares': '10',
    'filledShares': '5',
    'filledAmount': '1',
    'trades': [FILL],
}


def listing(*records: Row) -> Row:
    return ok({'list': list(records), 'total': len(records)})
