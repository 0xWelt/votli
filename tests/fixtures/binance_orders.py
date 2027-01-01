from tests.fixtures.binance import ALGO, STAMP, product


SHORT = 'BTCUSDT --position-side short --margin-mode cross --unit base --quantity 0.005 '
BATCH = 'trade place-batch-orders --side sell --symbol BTCUSDT --position-side short --margin-mode cross --unit base --order 95000 0.005 --order 96000 0.002'
PROTECT = 'trade place-algo-order --symbol ' + SHORT + '--sl 100000 --sl-type mark'
AMEND = 'trade amend-order --symbol BTCUSDT --order-id 123 --price 95300'
CANCEL = 'trade cancel-order --symbol BTCUSDT --order-ids 123'
REMOVE = 'trade cancel-algo-order --symbol BTCUSDT --algo-id 456'
CONFIG = {'dualSidePosition': True, 'canTrade': True, 'multiAssetsMargin': False}
INFO = {'symbols': [product()]}
END = STAMP + 1
START = END - 7 * 86_400_000
CONDITION = ALGO | {'createTime': START, 'triggerTime': 0, 'private': 'omit'}
INVERSE = 'BTCUSD_PERP'
CM_SCOPE = {'symbol': INVERSE, 'pair': 'BTCUSD', 'quoteAsset': 'USD', 'marginAsset': 'BTC'}
