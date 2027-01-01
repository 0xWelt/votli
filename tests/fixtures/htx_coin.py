from votli.exchanges.htx import coin_algo as algo

from tests.fixtures import inverse as inv
from tests.fixtures.htx import BAR, TICK, ok


P = inv.prefix('htx') + 'trade '
SYM = ' --symbol BTC-USD'
BASE: dict[str, object] = {
    'symbol': 'BTC',
    'contract_code': 'BTC-USD',
    'direction': 'buy',
    'volume': 5,
    'created_at': inv.MS - 1,
    'update_time': inv.MS,
    'status': 6,
    'order_id': 22,
    'order_id_str': '22',
}
TRIGGER = BASE | {'trigger_price': 49000, 'offset': 'open'}
TP = TRIGGER | {'tpsl_order_type': 'tp', 'offset': 'close'}
TRACK = BASE | {'offset': 'close', 'callback_rate': 0.013, 'active_price': 41000}


def page(*items: dict[str, object], n: int = 1, total: int | None = None) -> dict[str, object]:
    count = total if total is not None else len(items)
    return ok(
        {
            'orders': items,
            'total_size': count,
            'total_page': (count + algo.SIZE - 1) // algo.SIZE,
            'current_page': n,
        }
    )


PRE = (inv.SPEC['htx'], TICK, ok([BAR]))
CMD = (
    P
    + 'place-batch-orders'
    + SYM
    + ' --unit contract --margin-mode native --side buy --position-side long --order 100 1 --order 99 2'
)
SIZE = SYM + ' --quantity 2 --unit contract --margin-mode native --position-side long'
TP_REQ = P + 'place-algo-order' + SIZE + ' --tp 120 --tp-limit 119'
UP = (
    P
    + 'place-trigger-order'
    + SIZE
    + ' --side buy --order-type limit --price 109 --trigger-direction up --trigger-type last --trigger-price 110'
)
TRAIL = (
    P
    + 'place-trailing-stop'
    + SIZE
    + ' --activation-price 110 --trigger-type native --price-match optimal_5 --callback-pct 1.75'
)
CANCEL = P + 'cancel-algo-order' + SYM + ' --algo-id 22'
