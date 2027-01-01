import base64
import hmac
from typing import TYPE_CHECKING
from urllib.parse import unquote, urlsplit


if TYPE_CHECKING:
    from tests.rest_helpers import Wire


MS = 1700000000000
SYM = 'BTC-USDT'
P = '--venue htx '
S = P + '--product spot '
SPEC = {
    'contract_code': SYM,
    'symbol': 'BTC',
    'trade_partition': 'USDT',
    'contract_type': 'swap',
    'business_type': 'swap',
    'contract_status': 1,
    'volume_precision': 0,
    'price_tick': 0.1,
    'min_order_volume': 1,
    'contract_size': 0.001,
}
PAIR = {
    'symbol': 'btcusdt',
    'base-currency': 'btc',
    'quote-currency': 'usdt',
    'state': 'online',
    'api-trading': 'enabled',
    'price-precision': 2,
    'amount-precision': 6,
    'value-precision': 8,
    'limit-order-min-order-amt': 0.00001,
    'limit-order-max-order-amt': 1000,
    'min-order-value': 1,
    'sell-market-min-order-amt': 0.00001,
    'sell-market-max-order-amt': 30,
    'buy-market-max-order-value': 1500000,
}
BAR = {
    'id': MS // 1000,
    'open': 100,
    'close': 101,
    'high': 102,
    'low': 99,
    'amount': 0.001,
    'vol': 1,
    'trade_turnover': 0.1,
}
TICK = {'status': 'ok', 'tick': {'close': 100, 'ts': MS}}
MODE = {'position_mode': 'dual_side'}
NET = {'position_mode': 'single_side'}
POS = {
    'contract_code': SYM,
    'contract_type': 'swap',
    'position_side': 'both',
    'direction': 'buy',
    'margin_mode': 'cross',
    'volume': '3',
    'available': '3',
}
ORDER = {
    'order_id': '12',
    'client_order_id': '45',
    'contract_code': SYM,
    'position_side': 'long',
    'state': 'new',
}
ACCOUNT = {'type': 'spot', 'state': 'working', 'id': 404}
SO = {
    'account-id': 404,
    'id': 10,
    'symbol': 'btcusdt',
    'client-order-id': 'ABC',
    'type': 'buy-limit',
    'amount': '1',
    'state': 'submitted',
    'field-amount': '0',
}


def ok(data: object) -> dict[str, object]:
    return {'status': 'ok', 'data': data, 'ts': MS}


def v5(data: object) -> dict[str, object]:
    return {'code': 200, 'data': data, 'ts': MS}


def verify(api: Wire) -> None:
    method, url, _, _ = api.calls[-1]
    uri = urlsplit(url)
    query, signature = uri.query.rsplit('&Signature=', 1)
    assert query.split('&') == sorted(query.split('&'))
    raw = '\n'.join((method, api.host, uri.path, query)).encode()
    assert (
        unquote(signature) == base64.b64encode(hmac.digest(b'fake-secret', raw, 'sha256')).decode()
    )
    if method == 'POST':
        assert len(query.split('&')) == 4


CANCEL = P + 'trade cancel-all-orders --symbol BTC-USDT --order-kind '
CLOSE = P + 'trade close-position --symbol BTC-USDT --margin-mode cross --position-side long'
CMD = (
    P
    + 'trade place-batch-orders --symbol BTC-USDT --unit contract --margin-mode cross --side buy --position-side long --order 100 1 103 97 --order 99 2'
)
PREFLIGHT = [ok([SPEC]), TICK, ok([BAR])]
