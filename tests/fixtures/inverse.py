from tests.fixtures import bybit as by
from tests.fixtures import gate as ga
from tests.fixtures import htx as ht
from tests.fixtures import kucoin as ku
from tests.fixtures import mexc as mx
from tests.fixtures.binance import product
from tests.helpers import PRODUCT


P = '--product coin_perpetual '
MS = 1700000000000
SYMBOLS = {
    'okx': 'BTC-USD-SWAP',
    'kucoin': 'XBTUSDM',
    'binance': 'BTCUSD_PERP',
    'bybit': 'BTCUSD',
    'gate': 'BTC_USD',
    'mexc': 'BTC_USD',
    'htx': 'BTC-USD',
}
HOSTS = {
    'okx': 'openapi.okx.com',
    'kucoin': 'api-futures.kucoin.com',
    'binance': 'dapi.binance.com',
    'bybit': 'api.bybit.com',
    'gate': 'api.gateio.ws',
    'mexc': 'api.mexc.com',
    'htx': 'api.hbdm.com',
}
MX = mx.SPEC | {'symbol': 'BTC_USD', 'quoteCoin': 'USD', 'settleCoin': 'BTC', 'contractSize': 100}
KU = ku.SPEC | {
    'symbol': 'XBTUSDM',
    'quoteCurrency': 'USD',
    'settleCurrency': 'XBT',
    'isInverse': True,
    'multiplier': -1,
}
BY = by.PRODUCT | {
    'symbol': 'BTCUSD',
    'quoteCoin': 'USD',
    'settleCoin': 'BTC',
    'contractType': 'InversePerpetual',
    'lotSizeFilter': {
        'minOrderQty': '1',
        'maxOrderQty': '5000',
        'qtyStep': '1',
        'maxMktOrderQty': '5000',
        'minNotionalValue': '5',
    },
}
GA = ga.PRODUCT | {
    'name': 'BTC_USD',
    'type': 'inverse',
    'order_size_min': '1',
    'enable_decimal': False,
    'quanto_multiplier': '0',
}
OK = PRODUCT | {
    'instId': 'BTC-USD-SWAP',
    'ctType': 'inverse',
    'settleCcy': 'BTC',
    'ctValCcy': 'USD',
    'ctVal': '100',
}
HT = {
    'symbol': 'BTC',
    'contract_code': 'BTC-USD',
    'contract_size': 100,
    'price_tick': 0.1,
    'delivery_time': '',
    'contract_status': 1,
}
BN = product(
    'BTCUSD_PERP',
    pair='BTCUSD',
    baseAsset='BTC',
    quoteAsset='USD',
    contractStatus='TRADING',
    marginAsset='BTC',
    contractSize=100,
    filters=[
        {'filterType': 'LOT_SIZE', 'minQty': '1', 'maxQty': '5000', 'stepSize': '1'},
        {'filterType': 'MARKET_LOT_SIZE', 'minQty': '1', 'maxQty': '2000', 'stepSize': '1'},
        {'filterType': 'PRICE_FILTER', 'tickSize': '0.1', 'minPrice': '1', 'maxPrice': '1000000'},
    ],
)
PRICE = [{'symbol': 'BTCUSD_PERP', 'price': '100', 'time': MS}]
MARK = [{'symbol': 'BTCUSD_PERP', 'markPrice': '101', 'indexPrice': '101', 'time': MS}]
BPOS = {
    'symbol': 'BTCUSD_PERP',
    'positionSide': 'SHORT',
    'positionAmt': '-23',
    'marginType': 'cross',
}


def ok(item: object) -> dict[str, object]:
    return {'code': '0', 'data': [item]}


def inverse(item: object) -> dict[str, object]:
    return by.reply({'category': 'inverse', 'list': [item], 'nextPageCursor': ''})


SPEC = {
    'mexc': mx.good(MX),
    'kucoin': ku.good(KU),
    'binance': {'symbols': [BN]},
    'okx': ok(OK),
    'htx': ht.ok([HT]),
    'gate': GA,
    'bybit': inverse(BY),
}


def prefix(v: str) -> str:
    return P + '--venue ' + v + ' '


LIVE = {
    'symbol': 'BTCUSD_PERP',
    'orderId': 12,
    'clientOrderId': 'coin123',
    'status': 'NEW',
    'side': 'SELL',
    'positionSide': 'SHORT',
    'type': 'LIMIT',
    'price': '100',
    'origQty': '10',
    'executedQty': '0',
    'updateTime': MS,
    'closePosition': False,
    'reduceOnly': False,
}
CONFIG = ({'canTrade': True}, {'dualSidePosition': True})
