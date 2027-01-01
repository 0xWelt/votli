from tests.fixtures import inverse as inv


P = inv.prefix('binance') + 'trade '
S = ' --symbol BTCUSD_PERP'
D = ' --position-side short --margin-mode cross --unit contract'
BATCH = P + 'place-batch-orders' + S + D + ' --side sell --order 110 5 --order 120 8'
AMEND = P + 'amend-order' + S + ' --order-id 12 --price 110'
CHANGE = P + 'amend-batch-orders' + S + ' --unit contract --order 12 110 8 --order 13 120 10'
DELETE = P + 'cancel-order' + S + ' --order-ids 12 13'
ORDER = inv.LIVE | {'timeInForce': 'GTC', 'origType': 'LIMIT', 'priceMatch': 'NONE'}
SECOND = ORDER | {'orderId': 13, 'clientOrderId': 'coin234'}
INFO = inv.SPEC['binance']
START = [INFO, inv.PRICE, inv.MARK, *inv.CONFIG]
FRESH = [INFO, inv.MARK]
