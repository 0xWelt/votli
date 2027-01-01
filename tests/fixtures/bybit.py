from typing import TYPE_CHECKING


if TYPE_CHECKING:
    from votli.core.values import Row

PREFIX = '--venue bybit '
SYMBOL = 'BTCUSDT'
PRODUCT: Row = {
    'symbol': SYMBOL,
    'contractType': 'LinearPerpetual',
    'status': 'Trading',
    'baseCoin': 'BTC',
    'quoteCoin': 'USDT',
    'settleCoin': 'USDT',
    'deliveryTime': '0',
    'isPreListing': False,
    'unifiedMarginTrade': True,
    'priceFilter': {'tickSize': '0.1'},
    'lotSizeFilter': {
        'minOrderQty': '0.001',
        'maxOrderQty': '100',
        'qtyStep': '0.001',
        'maxMktOrderQty': '50',
        'minNotionalValue': '5',
    },
}
TICKER: Row = {'symbol': SYMBOL, 'lastPrice': '100000', 'markPrice': '100001'}
ORDER: Row = {
    'orderId': 'abc-123',
    'symbol': SYMBOL,
    'orderStatus': 'New',
    'orderLinkId': 'customer',
    'stopOrderType': 'UNKNOWN',
}
KEY: Row = {'readOnly': 0, 'permissions': {'ContractTrade': ['Order']}, 'apiKey': 'sensitive'}


def reply(result: Row) -> Row:
    return {'retCode': 0, 'result': result}


def page(*items: Row, cursor: str = '') -> Row:
    return reply({'category': 'linear', 'list': items, 'nextPageCursor': cursor})


DIRECTION = ' --symbol BTCUSDT --position-side short --margin-mode cross --unit base'
OPEN = (
    PREFIX + 'trade place-order' + DIRECTION + ' --side sell --quantity 0.002 --order-type market'
)
STOP = PREFIX + 'trade place-algo-order' + DIRECTION + ' --quantity 0.002 --tp 90000'
BATCH = (
    PREFIX
    + 'trade place-batch-orders'
    + DIRECTION
    + ' --side sell --order 101000 0.002 --order 102000 0.002'
)
POSITION: Row = {
    'symbol': SYMBOL,
    'positionIdx': 2,
    'side': 'Sell',
    'size': '0.005',
    'positionStatus': 'Normal',
    'isReduceOnly': False,
}
EXISTING = ORDER | {'orderType': 'Limit', 'positionIdx': 2, 'reduceOnly': False, 'cumExecQty': '0'}
TRIGGER = EXISTING | {
    'orderStatus': 'Untriggered',
    'stopOrderType': 'Stop',
    'orderType': 'Market',
    'side': 'Buy',
    'triggerDirection': 2,
    'reduceOnly': True,
}


def accepted() -> Row:
    return reply({'orderId': 'exchange-1', 'orderLinkId': 'order1'})


BATCH_STOPS = (
    PREFIX
    + 'trade place-batch-algo-orders'
    + DIRECTION
    + ' --trigger-type mark --order tp 90000 0.002 --order sl 110000 0.003 110050'
)
BYBIT_END = 1_800_000_000_000
PAST: Row = ORDER | {
    'qty': '2',
    'cumExecQty': '1',
    'side': 'Sell',
    'orderStatus': 'PartiallyFilled',
    'createdTime': str(BYBIT_END - 2),
    'updatedTime': str(BYBIT_END - 1),
    'extra': 'hidden',
}
