from tests.fixtures import amend_batch as amend
from tests.fixtures import binance_orders as bn
from tests.fixtures import bybit as by
from tests.fixtures import cancel_all as cancel
from tests.fixtures import close_position as close
from tests.fixtures import trailing as trail
from tests.fixtures import triggers as trigger
from tests.fixtures.binance import ALGO, MARGIN, ORDER, POSITION, quote


P = '--product usdc_perpetual '
HOSTS = {
    'binance': 'fapi.binance.com',
    'bybit': 'api.bybit.com',
    'bitget': 'api.bitget.com',
    'mexc': 'api.mexc.com',
    'kucoin': 'api-futures.kucoin.com',
}


def prefix(v: str) -> str:
    return P + '--venue ' + v + ' '


def binance_requests(action: str) -> tuple[str, list[object]]:
    if action in ('trailing', 'trigger', 'amend-batch'):
        return binance_special(action)
    if action == 'amend':
        return '--venue binance ' + bn.AMEND, [bn.INFO, bn.CONFIG, ORDER, ORDER, bn.INFO]
    if action == 'batch':
        return '--venue binance ' + bn.BATCH, [bn.INFO, bn.CONFIG, MARGIN, bn.INFO]
    if action == 'cancel':
        orders = [ORDER, ORDER | {'orderId': 124, 'clientOrderId': 'open.124'}]
        return '--venue binance ' + bn.CANCEL + ' 124', [
            bn.INFO,
            bn.CONFIG,
            orders,
            orders,
            bn.INFO,
        ]
    if action == 'remove':
        return '--venue binance ' + bn.REMOVE, [
            bn.INFO,
            bn.CONFIG,
            ALGO,
            [ALGO],
            ALGO,
            [ALGO],
            bn.INFO,
        ]
    if action == 'protect':
        price = quote(markPrice='92000')
        return '--venue binance ' + bn.PROTECT, [
            bn.INFO,
            price,
            bn.CONFIG,
            MARGIN,
            [POSITION],
            [ORDER],
            [],
            [POSITION],
            bn.INFO,
            price,
        ]
    raise AssertionError(action)


def binance_special(action: str) -> tuple[str, list[object]]:
    if action == 'amend-batch':
        return amend.cmd('binance'), amend.preflight('binance')
    if action == 'trailing':
        prices = trail.quotes('binance')
        return trail.command('binance'), prices + trail.prepare('binance') + prices
    prices = trigger.quotes('binance')
    return trigger.command('binance'), prices + trigger.prepare('binance', close=False) + prices


def bybit_cases() -> dict[str, tuple[str, list[object]]]:
    info = by.page(by.PRODUCT)
    prices = [info, by.page(by.TICKER)]
    margin = by.reply({'marginMode': 'REGULAR_MARGIN'})
    key = by.reply(by.KEY)
    current = by.page(by.POSITION)
    opening = [*prices, key, margin, current]
    stop = by.page(by.TRIGGER)
    trade = '--venue bybit trade '
    trigger_prices = trigger.quotes('bybit')
    trailing_prices = trail.quotes('bybit')
    return {
        'amend-batch': (amend.cmd('bybit'), amend.preflight('bybit')),
        'batch': (by.BATCH, opening),
        'batch-stops': (by.BATCH_STOPS, opening + prices),
        'amend': (
            trade + 'amend-order --symbol BTCUSDT --order-id abc-123 --price 101000',
            [*prices, key, by.page(by.EXISTING)],
        ),
        'cancel-many': (
            trade + 'cancel-order --symbol BTCUSDT --order-ids abc-123 def-456',
            [*prices, key, by.page(by.EXISTING), by.page(by.EXISTING | {'orderId': 'def-456'})],
        ),
        'protect': (by.STOP + ' --sl 110000', opening),
        'amend-stop': (
            trade
            + 'amend-algo-order'
            + by.DIRECTION
            + ' --quantity 0.001 --tp 92000 --algo-id abc-123',
            opening + [stop],
        ),
        'cancel-stop': (
            trade + 'cancel-algo-order --symbol BTCUSDT --algo-id abc-123',
            [*prices, key, stop],
        ),
        'trigger': (
            trigger.command('bybit'),
            trigger_prices + trigger.prepare('bybit', close=False) + trigger_prices,
        ),
        'trailing': (
            trail.command('bybit'),
            trailing_prices + trail.prepare('bybit') + trailing_prices,
        ),
        'close': (close.command('bybit'), [info, key, margin, current]),
        'cancel-all': (cancel.command('bybit', 'algo'), [info, stop]),
    }
