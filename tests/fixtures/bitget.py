from typing import TYPE_CHECKING


if TYPE_CHECKING:
    from votli.core.values import Row

PREFIX = '--venue bitget '
SYMBOL = 'BTCUSDT'
PRODUCT: Row = {
    'symbol': SYMBOL,
    'baseCoin': 'BTC',
    'quoteCoin': 'USDT',
    'supportMarginCoins': ['USDT'],
    'symbolType': 'perpetual',
    'symbolStatus': 'normal',
    'offTime': '-1',
    'minTradeNum': '0.0001',
    'priceEndStep': '5',
    'pricePlace': '2',
    'sizeMultiplier': '0.0001',
    'minTradeUSDT': '5',
    'maxMarketOrderQty': '10',
    'maxOrderQty': '100',
}
TICKER: Row = {'symbol': SYMBOL, 'lastPr': '100000', 'markPrice': '100001'}
ORDER: Row = {
    'symbol': SYMBOL,
    'orderId': '123',
    'clientOid': 'customer',
    'state': 'live',
    'posMode': 'hedge_mode',
    'marginMode': 'crossed',
    'marginCoin': 'USDT',
    'tradeSide': 'open',
    'orderType': 'limit',
    'force': 'gtc',
    'side': 'sell',
}
PLAN: Row = ORDER | {
    'planStatus': 'not_trigger',
    'planType': 'profit_plan',
    'posSide': 'short',
    'executePrice': '0',
}
KEY: Row = {'authorities': ['coow', 'cpor'], 'userId': 'sensitive'}


def reply(data: object) -> Row:
    return {'code': '00000', 'data': data}


DIR = ' --symbol BTCUSDT --position-side short --margin-mode cross --unit base'
OPEN = PREFIX + 'trade place-order' + DIR + ' --side sell --quantity 0.002 --order-type market'
BATCH = (
    PREFIX
    + 'trade place-batch-orders'
    + DIR
    + ' --side sell --order 101000 0.002 --order 102000 0.002'
)
STOP = PREFIX + 'trade place-algo-order' + DIR + ' --quantity 0.002 --tp 90000 --tp-type mark'
AMEND = (
    PREFIX
    + 'trade amend-order --symbol BTCUSDT --order-id 123 --unit base --price 95000 --quantity 0.002'
)
ACCOUNT: Row = {'marginCoin': 'USDT', 'posMode': 'hedge_mode', 'marginMode': 'crossed'}
POS: Row = ACCOUNT | {'symbol': SYMBOL, 'holdSide': 'short', 'available': '0.005', 'total': '0.009'}
