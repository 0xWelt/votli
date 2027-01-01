from tests.fixtures import inverse as inv
from tests.fixtures.binance import ALGO
from tests.fixtures.binance_coin import D, P, S


INFO = {
    'symbols': [
        inv.BN
        | {
            'orderTypes': [
                'LIMIT',
                'MARKET',
                'STOP_MARKET',
                'TAKE_PROFIT_MARKET',
                'STOP',
                'TAKE_PROFIT',
                'TRAILING_STOP_MARKET',
            ]
        }
    ]
}
PRICES = [INFO, inv.PRICE, inv.MARK]
RESERVED = [[inv.BPOS], [], [], [inv.BPOS]]
STOP = P + 'place-algo-order' + S + D + ' --quantity 2 --sl 110 --sl-type mark'
LIMIT = STOP + ' --sl-limit 111'
TRAIL = (
    P
    + 'place-trailing-stop'
    + S
    + D
    + ' --quantity 2 --activation-price 90 --callback-pct 1 --trigger-type mark'
)
OPEN = (
    P
    + 'place-trigger-order'
    + S
    + D
    + ' --side sell --quantity 2 --trigger-type mark --trigger-price 110 --trigger-direction up --order-type market'
)
CURRENT = ALGO | {'symbol': inv.SYMBOLS['binance'], 'quantity': '2', 'triggerPrice': '110'}
REMOVE = P + 'cancel-algo-order' + S + ' --algo-id 456'
