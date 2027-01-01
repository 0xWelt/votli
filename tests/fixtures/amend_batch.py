from tests.fixtures import bybit as by
from tests.fixtures import gate as gt
from tests.fixtures.binance import ORDER
from tests.fixtures.binance_orders import CONFIG, INFO
from tests.fixtures.okx import EXISTING
from tests.fixtures.public import SYMBOLS
from tests.helpers import PRODUCT


CHANGE = {
    'okx': ('99', '3', '/api/v5/trade/amend-batch-orders'),
    'binance': ('95300', '0.003', '/fapi/v1/batchOrders'),
    'gate': ('2001', '1.1', gt.ROUTE + 'batch_amend_orders'),
    'bybit': ('99000', '0.002', '/v5/order/amend-batch'),
}


def cmd(v: str) -> str:
    price, size, _ = CHANGE[v]
    unit = 'contract' if v in ('okx', 'gate') else 'base'
    return f'--venue {v} trade amend-batch-orders --symbol {SYMBOLS[v]} --unit {unit} --order 123 {price} {size} --order 456 {price} {size}'


def preflight(v: str) -> list[object]:
    if v == 'gate':
        return [gt.PRODUCT, [gt.TICKER], gt.ACCOUNT, gt.ORDER, gt.ORDER | {'id': 456}]
    if v == 'bybit':
        return [
            by.page(by.PRODUCT),
            by.page(by.TICKER),
            by.reply(by.KEY),
            *[by.page(by.EXISTING | {'orderId': str(i)}) for i in (123, 456)],
        ]
    if v == 'binance':
        orders = [ORDER, ORDER | {'orderId': 456, 'clientOrderId': 'open.456'}]
        return [INFO, CONFIG, *orders, *orders, INFO]
    product = {'code': '0', 'data': [PRODUCT]}
    orders = [{'code': '0', 'data': [EXISTING | {'ordId': str(i)}]} for i in (123, 456)]
    return [
        product,
        {'code': '0', 'data': [{'posMode': 'long_short_mode'}]},
        *orders,
        *orders,
        product,
    ]
