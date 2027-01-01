from tests.fixtures.mexc import SYM, F


LOOKUP = F + 'trade get-algo-order --symbol BTC_USDT --algo-id 62'
CANCEL = F + 'trade cancel-algo-order --symbol BTC_USDT --algo-id 62'
STOP = {
    'id': 62,
    'symbol': SYM,
    'positionId': 8,
    'orderId': 201,
    'placeOrderId': 0,
    'state': 1,
    'isFinished': 0,
    'takeProfitPrice': '50000',
    'private': 'omit',
}
SIZE = ' --symbol BTC_USDT --quantity 2 --position-side short --margin-mode cross --unit contract'
TP = F + 'trade place-algo-order' + SIZE + ' --tp 47000 --tp-type mark'
AMEND = F + 'trade amend-algo-order' + SIZE + ' --algo-id 62 --tp 46000'
PLAN = STOP | {
    'positionId': 9,
    'positionType': 2,
    'orderId': 0,
    'vol': 2,
    'volType': 1,
    'profitLossVolType': 'SAME',
    'takeProfitReverse': 2,
    'takeProfitType': 0,
}
