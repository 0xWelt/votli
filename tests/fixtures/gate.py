import hashlib
import hmac
from typing import TYPE_CHECKING
from urllib.parse import urlsplit


if TYPE_CHECKING:
    from votli.core.values import Row

PREFIX = '--venue gate '
SYMBOL = 'ETH_USDT'
SUFFIX = ' --symbol ' + SYMBOL
ROUTE = '/api/v4/futures/usdt/'
PRODUCT: Row = {
    'name': SYMBOL,
    'type': 'direct',
    'status': 'trading',
    'in_delisting': False,
    'enable_decimal': True,
    'order_size_min': '0.1',
    'order_size_max': '10000',
    'market_order_size_max': '800',
    'order_price_round': '0.01',
    'quanto_multiplier': '0.01',
}
TICKER: Row = {'contract': SYMBOL, 'last': '2000', 'mark_price': '2001'}
ACCOUNT: Row = {
    'position_mode': 'dual',
    'in_dual_mode': True,
    'currency': 'USDT',
    'user': 'sensitive',
    'total': '5',
}
POS: Row = {
    'contract': SYMBOL,
    'mode': 'dual_short',
    'pos_margin_mode': 'cross',
    'size': '-5.2',
    'leverage': '0',
}
ORDER: Row = {
    'contract': SYMBOL,
    'text': 't-client.1',
    'id': 123,
    'size': '-1.5',
    'left': '-1.5',
    'status': 'open',
    'price': '2010',
    'is_reduce_only': False,
    'is_close': False,
}
PLAN: Row = {
    'order_type': 'plan-close-short-position',
    'initial': {
        'contract': SYMBOL,
        'amount': '1.2',
        'price': '0',
        'tif': 'ioc',
        'reduce_only': True,
    },
    'trigger': {'price': '2100', 'rule': 1, 'price_type': 0, 'strategy_type': 0},
    'id': 123,
    'id_string': '123',
    'status': 'open',
}


def verify_signature(call: tuple[str, str, dict[str, str], bytes]) -> None:
    method, url, headers, body = call
    parts = urlsplit(url)
    assert headers['KEY'] == 'fake-key'
    assert headers['X-Gate-Size-Decimal'] == '1'
    assert len(headers['Timestamp']) == 10
    data = '\n'.join(
        [method, parts.path, parts.query, hashlib.sha512(body).hexdigest(), headers['Timestamp']]
    )
    assert headers['SIGN'] == hmac.new(b'fake-secret', data.encode(), hashlib.sha512).hexdigest()


DIRECTION = SUFFIX + ' --position-side short --margin-mode cross --unit contract'
OPEN = PREFIX + 'trade place-order' + DIRECTION + ' --side sell --quantity 1.5 --order-type market'
BATCH = (
    PREFIX
    + 'trade place-batch-orders'
    + DIRECTION
    + ' --side sell --order 2010 1.5 --order 2020 1.7'
)
STOP = PREFIX + 'trade place-algo-order' + DIRECTION + ' --quantity 1.5 --sl 2100 --sl-type mark'
AMEND = PREFIX + 'trade amend-order' + SUFFIX + ' --order-id 123 --quantity 1.1 --price 2000'
CANCEL = PREFIX + 'trade cancel-order' + SUFFIX + ' --order-ids 123'
SHORT = [POS]
