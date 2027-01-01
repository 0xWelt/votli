from tests.fixtures.kucoin import ORDER, POS, F


ALGO = ORDER | {
    'stop': 'up',
    'stopPriceType': 'MP',
    'stopPrice': '108',
    'stopTriggered': False,
    'cancelExist': False,
    'private': 'test-only',
}
LOOKUP = F + 'trade get-algo-order --symbol XBTUSDTM --algo-id 1234'
CANCEL = F + 'trade cancel-algo-order --symbol XBTUSDTM --algo-id 1234'
SIZE = ' --symbol XBTUSDTM --quantity 2 --unit contract --margin-mode cross --position-side short'
PROTECT = F + 'trade place-algo-order' + SIZE
TRIGGER = (
    F
    + 'trade place-trigger-order'
    + SIZE
    + ' --trigger-direction up --trigger-type mark --trigger-price 115 --order-type market'
)
SELL = TRIGGER + ' --side sell --leverage 3'
HEDGE = POS | {'positionSide': 'SHORT'}
