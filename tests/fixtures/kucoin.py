import base64
import hmac
from typing import TYPE_CHECKING


if TYPE_CHECKING:
    from collections.abc import Mapping

F = '--venue kucoin '
S = F + '--product spot '
SYM = 'XBTUSDTM'
MS = 1700000000000
SPEC = {
    'symbol': SYM,
    'baseCurrency': 'XBT',
    'quoteCurrency': 'USDT',
    'settleCurrency': 'USDT',
    'isInverse': False,
    'expireDate': None,
    'status': 'Open',
    'multiplier': 0.001,
    'lotSize': 1,
    'tickSize': 0.1,
    'maxOrderQty': 500,
    'marketMaxOrderQty': 200,
    'indexPrice': 99,
    'markPrice': 101,
    'lastTradePrice': 100,
    'openInterest': '520',
}
SPOT = {
    'symbol': 'BTC-USDT',
    'baseCurrency': 'BTC',
    'quoteCurrency': 'USDT',
    'baseMinSize': '0.00001',
    'baseMaxSize': '500',
    'baseIncrement': '0.00001',
    'quoteIncrement': '0.01',
    'priceIncrement': '0.1',
    'enableTrading': True,
    'minFunds': '0.1',
    'quoteMinSize': '0.1',
    'quoteMaxSize': '500000',
}
POS = {'symbol': SYM, 'currentQty': -3, 'crossMode': True, 'isOpen': True, 'positionSide': 'BOTH'}
MODE = {'positionMode': 1}
MARGIN = {'symbol': SYM, 'marginMode': 'CROSS'}
ORDER = {
    'symbol': SYM,
    'id': '1234',
    'positionSide': 'SHORT',
    'isActive': True,
    'clientOid': 'ABC123',
}
SO = {
    'symbol': 'BTC-USDT',
    'id': 'A1',
    'side': 'buy',
    'active': True,
    'size': '1',
    'dealSize': '0',
    'type': 'limit',
    'clientOid': 'ABC123',
}


def good(value: object) -> dict[str, object]:
    return {'code': '200000', 'data': value}


def signed(value: bytes) -> str:
    return base64.b64encode(hmac.digest(b'fake-secret', value, 'sha256')).decode()


def page(*items: dict[str, object], **changes: object) -> dict[str, object]:
    n = len(items)
    return good(
        {
            'currentPage': 1,
            'pageSize': 50,
            'totalNum': n,
            'totalPage': (n + 49) // 50,
            'items': items,
            **changes,
        }
    )


CANCEL = F + 'trade cancel-all-orders --symbol XBTUSDTM --order-kind '
CLOSE = F + 'trade close-position --symbol XBTUSDTM --position-side short --margin-mode cross'
HEDGE = POS | {'positionSide': 'SHORT'}


def active(*items: Mapping[str, object]) -> dict[str, object]:
    return page(*(dict(i) for i in items), pageSize=100)


CMD = (
    F
    + 'trade place-batch-orders --symbol XBTUSDTM --side sell --position-side short --margin-mode cross --unit contract --order 100 2 --order 101 1'
)
OPEN = CMD + ' --leverage 3'
STOPS = (
    F
    + 'trade place-batch-algo-orders --symbol XBTUSDTM --unit contract --margin-mode cross --position-side short --trigger-type mark --order tp 92 1 --order sl 104 2 105'
)
