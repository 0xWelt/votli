from datetime import UTC, datetime
from typing import TYPE_CHECKING

from tests.fixtures import bybit as by
from tests.fixtures import htx as ht
from tests.fixtures import inverse as cm
from tests.fixtures import kucoin as ku
from tests.fixtures.binance import product
from tests.rest_helpers import Wire


if TYPE_CHECKING:
    import pytest

    from votli.core.values import Row

COIN = 'coin_futures'
LINEAR = 'usdt_futures'
DATE = int(datetime(2099, 12, 25, 8, tzinfo=UTC).timestamp() * 1000)
OKX = 'BTC-USD-991225'
BINANCE_COIN = 'BTCUSD_991225'
BINANCE_USDT = 'BTCUSDT_991225'
BYBIT_COIN = 'BTCUSDZ99'
BYBIT_USDT = 'BTCUSDT-25DEC99'
KUCOIN = 'XBTMZ99'
HTX_COIN = 'BTC991225'
HTX_USDT = 'BTC-USDT-991225'
GATE = 'BTC_USDT_20991225'
HT = {'contract_type': 'quarter', 'delivery_date': '20991225', 'delivery_time': str(DATE)}
DATA: dict[str, Row] = {
    OKX: cm.OK
    | {'instId': OKX, 'instType': 'FUTURES', 'instFamily': 'BTC-USD', 'expTime': str(DATE)},
    BINANCE_COIN: cm.BN
    | {'symbol': BINANCE_COIN, 'contractType': 'CURRENT_QUARTER', 'deliveryDate': DATE},
    BINANCE_USDT: product()
    | {'symbol': BINANCE_USDT, 'contractType': 'NEXT_QUARTER', 'deliveryDate': DATE},
    BYBIT_COIN: cm.BY
    | {'symbol': BYBIT_COIN, 'contractType': 'InverseFutures', 'deliveryTime': str(DATE)},
    BYBIT_USDT: by.PRODUCT
    | {'symbol': BYBIT_USDT, 'contractType': 'LinearFutures', 'deliveryTime': str(DATE)},
    KUCOIN: cm.KU | {'symbol': KUCOIN, 'expireDate': DATE, 'settleDate': DATE},
    HTX_COIN: cm.HT | HT | {'contract_code': HTX_COIN},
    HTX_USDT: ht.SPEC
    | HT
    | {
        'contract_code': HTX_USDT,
        'pair': 'BTC-USDT',
        'support_margin_mode': 'cross',
        'business_type': 'futures',
    },
    GATE: {
        'name': GATE,
        'type': 'direct',
        'underlying': 'BTC_USDT',
        'in_delisting': False,
        'expire_time': DATE // 1000,
        'order_size_min': 1,
        'order_size_max': 1000,
        'order_price_round': '0.1',
        'quanto_multiplier': '0.0001',
        'position_size': 45,
    },
}
SYMBOLS = {
    COIN: {
        'okx': OKX,
        'binance': BINANCE_COIN,
        'bybit': BYBIT_COIN,
        'kucoin': KUCOIN,
        'htx': HTX_COIN,
    },
    LINEAR: {'binance': BINANCE_USDT, 'bybit': BYBIT_USDT, 'htx': HTX_USDT, 'gate': GATE},
}
GATE_TICK = {'contract': GATE, 'last': '100', 'mark_price': '101', 'index_price': '100'}
ACCOUNT = {'currency': 'USDT', 'position_mode': 'single', 'in_dual_mode': False}
POSITION = {'contract': GATE, 'leverage': '0', 'mode': 'single', 'size': -14}


def envelope(symbol: str, item: Row) -> object:
    if symbol == OKX:
        return cm.ok(item)
    if symbol in (BINANCE_COIN, BINANCE_USDT):
        return {'symbols': [item]}
    if symbol in (BYBIT_COIN, BYBIT_USDT):
        return cm.inverse(item) if symbol == BYBIT_COIN else by.page(item)
    if symbol == KUCOIN:
        return ku.good(item)
    if symbol in (HTX_COIN, HTX_USDT):
        return ht.ok([item])
    return item


def family(symbol: str) -> str:
    return COIN if symbol in SYMBOLS[COIN].values() else LINEAR


def venue(symbol: str) -> str:
    return next(k for k, v in SYMBOLS[family(symbol)].items() if v == symbol)


def prefix(symbol: str) -> str:
    return f'--venue {venue(symbol)} --product {family(symbol)} '


def intercepted(monkeypatch: pytest.MonkeyPatch, symbol: str) -> Wire:
    key = venue(symbol)
    return Wire(monkeypatch, key, 'fapi.binance.com' if symbol == BINANCE_USDT else cm.HOSTS[key])
