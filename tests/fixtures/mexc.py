F = '--venue mexc '
S = F + '--product spot '
SYM = 'BTC_USDT'
MS = 1700000000000


def good(value: object) -> dict[str, object]:
    return {'code': 0, 'success': True, 'data': value}


SPEC = {
    'symbol': SYM,
    'baseCoin': 'BTC',
    'quoteCoin': 'USDT',
    'settleCoin': 'USDT',
    'contractSize': 0.0001,
    'priceUnit': 0.1,
    'volUnit': 1,
    'minVol': 1,
    'maxVol': 5000,
    'limitMaxVol': 8000,
    'apiAllowed': True,
    'positionOpenType': 3,
    'futureType': 1,
    'state': 0,
}
TICK = {
    'symbol': SYM,
    'lastPrice': 50000,
    'fairPrice': 50001,
    'indexPrice': 50002,
    'holdVol': 42,
    'timestamp': MS,
}
SPOT = {
    'symbol': 'BTCUSDT',
    'status': '1',
    'baseAsset': 'BTC',
    'quoteAsset': 'USDT',
    'tradeSideType': 1,
    'orderTypes': ['LIMIT', 'MARKET', 'LIMIT_MAKER'],
    'isSpotTradingAllowed': True,
    'baseSizePrecision': '0.000001',
    'baseAssetPrecision': 8,
    'quoteAssetPrecision': 2,
    'quotePrecision': 2,
    'quoteAmountPrecisionMarket': '1',
}
CASH = {'symbols': [SPOT]}
ORDER = {
    'symbol': SYM,
    'orderId': '1234',
    'state': 2,
    'side': 3,
    'positionMode': 1,
    'orderType': 1,
    'dealVol': 1,
    'vol': 5,
}
SO = {
    'symbol': 'BTCUSDT',
    'type': 'LIMIT',
    'orderId': 'abc12',
    'status': 'NEW',
    'side': 'BUY',
    'clientOrderId': 'abc',
    'Qty': '1',
    'executedQty': '0',
}
POS = {
    'symbol': SYM,
    'positionId': 9,
    'state': 1,
    'holdVol': 5,
    'frozenVol': 1,
    'openType': 2,
    'positionType': 2,
}
LEVEL = {'positionType': 2, 'openType': 2, 'leverage': 7}
BATCH = (
    F
    + 'trade place-batch-orders --symbol BTC_USDT --unit contract --side sell --margin-mode cross --position-side short --order 51000 1 --order 52000 2'
)
CMD = BATCH + ' --self-trade-prevention cancel-maker'
CANCEL = F + 'trade cancel-all-orders --symbol BTC_USDT --order-kind '
PENDING = {'id': '8', 'symbol': SYM, 'state': 1, 'isFinished': 0}
BASE = (
    F
    + 'trade place-trigger-order --symbol BTC_USDT --quantity 2 --unit contract --margin-mode cross --position-side short --trigger-direction up --trigger-price 52000 --trigger-type mark '
)
OPEN = BASE + '--side sell --order-type market --validity-hours 24'
TRAIL = (
    F
    + 'trade place-trailing-stop --symbol BTC_USDT --quantity 2 --unit contract --margin-mode cross --position-side short --trigger-type index --callback-distance 52.1'
)
