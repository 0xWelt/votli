from datetime import UTC, datetime
from typing import TYPE_CHECKING

import pytest

from votli.exchanges.gate.options import OptionOrders as GateOptions
from votli.products.derivatives.orders import Orders

from tests.rest_helpers import Wire


if TYPE_CHECKING:
    from votli.core.values import Row

P = '--product option '
MS = int(datetime(2099, 12, 25, 8, tzinfo=UTC).timestamp() * 1000)
NOW = 1700000000000
HOSTS = {
    'okx': 'openapi.okx.com',
    'bybit': 'api.bybit.com',
    'binance': 'eapi.binance.com',
    'gate': 'api.gateio.ws',
}
SYMBOLS = {
    'okx': 'BTC-USD-991225-50000-C',
    'bybit': 'BTC-25DEC99-50000-C-USDT',
    'binance': 'BTC-991225-50000-C',
    'gate': 'BTC_USDT-20991225-50000-C',
}
OK = SYMBOLS['okx']
BN = SYMBOLS['binance']
BY = SYMBOLS['bybit']
GA = SYMBOLS['gate']
LINEAR = OK.replace('USD', 'USD_UM')
SID = 'opt123'
GID = 't-opt123'


def ok(*items: object) -> Row:
    return {'code': '0', 'data': list(items)}


def reply(item: Row) -> Row:
    return {'retCode': 0, 'result': item}


def by(*items: object) -> Row:
    return reply({'list': list(items), 'category': 'option', 'nextPageCursor': ''})


TICKS = {
    'instFamily': 'BTC-USD',
    'instType': 'OPTION',
    'tickBand': [
        {'minPx': '0', 'maxPx': '0.005', 'tickSz': '0.0001'},
        {'minPx': '0.005', 'maxPx': '100', 'tickSz': '0.0005'},
    ],
}
OKX = {
    'instId': OK,
    'instType': 'OPTION',
    'instFamily': 'BTC-USD',
    'uly': 'BTC-USD',
    'ruleType': 'normal',
    'state': 'live',
    'optType': 'C',
    'ctType': 'inverse',
    'ctValCcy': 'BTC',
    'settleCcy': 'BTC',
    'ctVal': '1',
    'ctMult': '0.01',
    'expTime': str(MS),
    'tickSz': '0.0001',
    'lotSz': '1',
    'minSz': '1',
    'maxLmtSz': '100',
    'stk': '50000',
}
BYBIT = {
    'symbol': BY,
    'status': 'Trading',
    'baseCoin': 'BTC',
    'quoteCoin': 'USDT',
    'settleCoin': 'USDT',
    'optionsType': 'Call',
    'deliveryTime': str(MS),
    'lotSizeFilter': {'minOrderQty': '0.01', 'maxOrderQty': '500', 'qtyStep': '0.01'},
    'priceFilter': {
        'minPrice': '1',
        'maxPrice': '200000',
        'tickSize': '5',
        'tickSizeStep': [
            {'min': '0', 'max': '100', 'tickSize': '1'},
            {'min': '100', 'max': '', 'tickSize': '5'},
        ],
    },
}
BINANCE = {
    'symbol': BN,
    'status': 'TRADING',
    'contractType': 'CRYPTO_OPTIONS',
    'underlyingType': 'CRYPTO',
    'side': 'CALL',
    'quoteAsset': 'USDT',
    'underlying': 'BTCUSDT',
    'strikePrice': '50000.00',
    'unit': 1,
    'expiryDate': MS,
    'filters': [
        {'filterType': 'PRICE_FILTER', 'minPrice': '1000', 'maxPrice': '8000', 'tickSize': '5'},
        {'filterType': 'LOT_SIZE', 'minQty': '0.01', 'maxQty': '100', 'stepSize': '0.01'},
    ],
}
CONTRACT = {
    'baseAsset': 'BTC',
    'underlying': 'BTCUSDT',
    'quoteAsset': 'USDT',
    'settleAsset': 'USDT',
    'nakedSell': True,
}
GATE = {
    'name': GA,
    'is_active': True,
    'is_call': True,
    'underlying': 'BTC_USDT',
    'strike_price': '50000',
    'expiration_time': MS // 1000,
    'multiplier': '0.01',
    'order_price_round': '1',
    'mark_price_down': '1000',
    'mark_price_up': '8000',
    'order_size_min': 1,
    'order_size_max': 100,
}
SPECS: dict[str, Row] = {'okx': OKX, 'bybit': BYBIT, 'binance': BINANCE, 'gate': GATE}
KEY = reply({'readOnly': 0, 'permissions': {'Options': ['OptionsTrade']}})
CONFIG = ok({'perm': 'read_only,trade', 'acctLv': '3'})
TRADES = {
    'okx': {
        'instType': 'OPTION',
        'instId': OK,
        'ordId': '12',
        'clOrdId': SID,
        'state': 'live',
        'side': 'buy',
        'px': '0.1',
        'sz': '1',
    },
    'binance': {
        'symbol': BN,
        'orderId': 12,
        'clientOrderId': SID,
        'status': 'NEW',
        'side': 'BUY',
        'quantity': '0.01',
        'price': '5000',
        'type': 'LIMIT',
        'reduceOnly': False,
    },
    'bybit': {
        'symbol': BY,
        'orderId': '12',
        'orderLinkId': SID,
        'orderStatus': 'New',
        'qty': '0.01',
        'price': '5000',
    },
    'gate': {
        'contract': GA,
        'text': GID,
        'id': 12,
        'size': 1,
        'is_reduce_only': False,
        'status': 'open',
        'price': '5000',
    },
}


@pytest.fixture(params=list(HOSTS))
def api(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> Wire:
    monkeypatch.setattr(Orders, 'new_id', staticmethod(lambda: SID))
    monkeypatch.setattr(GateOptions, 'new_id', staticmethod(lambda: GID))
    return Wire(monkeypatch, request.param, HOSTS[request.param])


def prefix(v: str) -> str:
    return '--venue ' + v + ' ' + P


def order(v: str) -> str:
    price = '0.1' if v == 'okx' else '5000'
    mode = 'isolated' if v == 'okx' else 'native'
    qty = '1' if v in ('okx', 'gate') else '0.01'
    unit = 'base' if v == 'bybit' else 'contract'
    return (
        prefix(v)
        + f'trade place-order --symbol {SYMBOLS[v]} --position-mode one-way --side buy --position-side long --margin-mode {mode} --order-type limit --price {price} --quantity {qty} --unit {unit}'
    )


def spec(api: Wire, changes: Row | None = None, *, chain: bool = False) -> None:
    item = SPECS[api.venue] | (changes or {})
    if api.venue == 'okx':
        api.reply(ok(item), ok(TICKS))
    elif api.venue == 'bybit':
        api.reply(by(item))
    elif api.venue == 'gate':
        api.reply([item] if chain else item)
    else:
        api.reply({'optionSymbols': [item], 'optionContracts': [CONTRACT]})


def ready(api: Wire, position: Row | None = None) -> None:
    spec(api)
    items = [] if position is None else [position]
    if api.venue == 'okx':
        api.reply(CONFIG, ok(*items))
    elif api.venue == 'bybit':
        api.reply(KEY, by(*items))
    else:
        api.reply(items)


def ack(api: Wire, **changes: object) -> object:
    data: Row = TRADES[api.venue] | changes
    if api.venue == 'okx':
        return ok(data | {'sCode': '0'})
    if api.venue == 'bybit':
        return reply(data)
    return data


def order_info(v: str, **changes: object) -> object:
    item = TRADES[v] | changes
    if v == 'okx':
        return ok(item)
    if v == 'bybit':
        return by(item)
    return item


def position(v: str, qty: str = '1') -> Row:
    positions: dict[str, Row] = {
        'okx': {
            'instId': OK,
            'instType': 'OPTION',
            'posSide': 'net',
            'pos': qty,
            'mgnMode': 'isolated',
        },
        'gate': {'contract': GA, 'size': int(qty), 'underlying': 'BTC_USDT'},
        'bybit': {'symbol': BY, 'side': 'Buy', 'size': qty, 'positionIdx': 0},
        'binance': {'symbol': BN, 'quantity': qty, 'side': 'LONG'},
    }
    return positions[v]


def by_ack(case: str) -> object:
    if case == 'timeout':
        return TimeoutError()
    details = [{'code': 0}, {'code': 110007 if case == 'partial' else 0}]
    entries = [
        {'orderId': '12', 'orderLinkId': 'option1', 'category': 'option', 'symbol': BY},
        {
            'orderId': '12' if case == 'duplicate' else '13',
            'orderLinkId': 'option2',
            'symbol': BY,
            'category': 'linear' if case == 'other' else 'option',
        },
    ]
    if case == 'swapped':
        entries.reverse()
    if case == 'short':
        details.pop()
    return reply({'list': entries}) | {'retExtInfo': {'list': details}}
