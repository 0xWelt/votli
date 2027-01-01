import base64
import hmac
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

from votli.auth import profiles

from tests.rest_helpers import Wire


if TYPE_CHECKING:
    import pytest

    from votli.core.values import Row

PREFIX = '--venue limitless --product prediction '
SYMBOL = 'example-up-or-down-5-min-1956528000'
KEY = ' --symbol ' + SYMBOL
SERIES = 'example-5min-price'
YES = str(2**254)
NO = str(2**255)
EXCHANGE = '0x' + '15' * 20
FEE = '0x' + '25' * 20
USDC = '0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913'
START = '2032-01-01T00:00:00.000Z'
END = '2032-01-01T00:05:00.000Z'
EXPIRY = 1956528300000
VENUE = {'exchange': EXCHANGE, 'adapter': None, 'feeModule': FEE, 'feeModuleType': 'COLLATERAL'}
DATA: Row = {
    'id': 292,
    'conditionId': '0x' + '3a' * 32,
    'slug': SYMBOL,
    'stableSlug': SERIES,
    'marketType': 'single',
    'tradeType': 'clob',
    'title': 'Example Up or Down',
    'startAt': START,
    'expirationTimestamp': EXPIRY,
    'status': 'FUNDED',
    'expired': False,
    'tokens': {'yes': YES, 'no': NO},
    'prices': [0.437, 0.563],
    'collateralToken': {'symbol': 'USDC', 'decimals': 6, 'address': USDC},
    'venue': VENUE,
    'metadata': {'fee': True},
}
AMM = DATA | {'tradeType': 'amm', 'prices': [43, 57], 'tokens': None, 'venue': None}
SLOT = {'slug': SYMBOL, 'startAt': START, 'endAt': END, 'tradable': True, 'state': 'OPEN'}
TIMELINE = {'anchor': {'slug': SYMBOL}, 'current': SLOT, 'next': None, 'batch': [SLOT]}


def connect(monkeypatch: pytest.MonkeyPatch) -> Wire:
    return Wire(monkeypatch, 'limitless', 'api.limitless.exchange')


ADDR = '0x' + '91' * 20
PROFILE = {
    'id': 77,
    'account': ADDR,
    'tradeWalletOption': 'eoa',
    'smartWallet': None,
    'effectiveFeeRateBps': 175,
    'bio': 'private',
}
TOKENS = [{'tokenId': 'sample', 'scopes': ['trading']}, {'tokenId': 'other', 'scopes': ['private']}]
OID = 'd22fa200-c481-45de-9750-5c97634c1211'
ORDER: Row = {
    'marketId': '292',
    'ownerId': 77,
    'id': OID,
    'tokenId': YES,
    'side': 0,
    'market': {'slug': SYMBOL},
    'makerAmount': '5000000',
    'takerAmount': '10000000',
    'signature': 'private',
    'orderType': 'GTC',
}
TOTALS = {
    'contractsGross': '5000000',
    'contractsNet': '5000000',
    'contractsFee': '0',
    'usdGross': '2500000',
    'usdNet': '2500000',
    'usdFee': '0',
}
EXEC = {'matched': True, 'settlementStatus': 'RETRYING', 'clientOrderId': 'c1', 'totalsRaw': TOTALS}


def found(item: Row) -> Row:
    return {
        'results': [{'status': 'found', 'index': 0, 'data': {'order': item, 'execution': EXEC}}]
    }


def login(api: Wire) -> None:
    profiles.save(api.venue, lambda: ('sample', base64.b64encode(b'synthetic').decode()))


def verify(api: Wire) -> None:
    method, url, headers, body = api.calls[-1]
    parts = urlsplit(url)
    target = parts.path + ('?' + parts.query if parts.query else '')
    payload = (headers['lmts-timestamp'] + '\n' + method + '\n' + target + '\n').encode() + body
    assert headers['lmts-api-key'] == 'sample'
    assert (
        headers['lmts-signature']
        == base64.b64encode(hmac.digest(b'synthetic', payload, 'sha256')).decode()
    )
    assert 'x-on-behalf-of' not in headers
