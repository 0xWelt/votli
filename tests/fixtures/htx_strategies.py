from tests.fixtures.htx import POS, SYM, P


LOOKUP = P + 'trade get-algo-order --symbol BTC-USDT --algo-id 45'
CANCEL = P + 'trade cancel-algo-order --symbol BTC-USDT --algo-id 45'
ALGO = {
    'contract_code': SYM,
    'type': 'sl',
    'algo_id': '45',
    'algo_client_order_id': '98',
    'position_side': 'long',
    'state': 'active',
    'margin_mode': 'cross',
    'sl_trigger_price': '88',
    'private': 'omit',
}
SIZE = ' --symbol BTC-USDT --margin-mode cross --position-side long --quantity 2 --unit contract'
PROTECT = P + 'trade place-algo-order' + SIZE
LONG = POS | {'position_side': 'long'}
TRIGGER = (
    P
    + 'trade place-trigger-order'
    + SIZE
    + ' --order-type limit --price 115 --trigger-price 110 --trigger-type last --trigger-direction up'
)
BUY = TRIGGER + ' --side buy'
TRAIL = (
    P
    + 'trade place-trailing-stop'
    + SIZE
    + ' --callback-pct 5 --price-match optimal_10 --trigger-type native'
)
