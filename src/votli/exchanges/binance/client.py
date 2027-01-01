"""Binance signed REST. No redirect, fallback or automatic replay."""

import hmac
import json
import re
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING
from urllib.parse import parse_qs, urlencode

from votli.auth.profiles import credential
from votli.core import transport
from votli.core.transport import Network


if TYPE_CHECKING:
    from votli.core.values import Row


@dataclass(frozen=True, repr=False)
class BinanceAuth:
    key: str
    secret: str

    def __post_init__(self) -> None:
        if not all(re.fullmatch(r'[!-~]+', part) for part in (self.key, self.secret)):
            raise ValueError('凭据为空或含不支持的字符')


def credentials(label: str | None = None) -> BinanceAuth:
    return BinanceAuth(*credential('binance', label=label))


FUTURES_HOST = 'fapi.binance.com'
COIN_HOST = 'dapi.binance.com'
OPTIONS_HOST = 'eapi.binance.com'
WALLET_HOST = 'api.binance.com'
FUTURES = 'https://' + FUTURES_HOST
COIN = 'https://' + COIN_HOST
OPTIONS = 'https://' + OPTIONS_HOST
WALLET = 'https://' + WALLET_HOST
SPOT_NETWORK = Network(frozenset({WALLET_HOST}), account='binance')
CONTRACT_NETWORK = Network(frozenset({WALLET_HOST, FUTURES_HOST}), account='binance')
COIN_NETWORK = Network(frozenset({WALLET_HOST, COIN_HOST}), account='binance')
OPTION_NETWORK = Network(frozenset({WALLET_HOST, OPTIONS_HOST}), account='binance')
MARKET = 'market'
ACCOUNT = 'account'
TRADE = 'trade'
PERMISSIONS = 'permissions'


@dataclass(frozen=True)
class Endpoint:
    api: str
    operation: str
    path: str
    method: str = 'GET'


RATIO_NAMES = {
    'accounts': 'globalLongShortAccountRatio',
    'top-accounts': 'topLongShortAccountRatio',
    'top-positions': 'topLongShortPositionRatio',
}
RATIOS = {k: Endpoint(MARKET, v, '/futures/data/' + v) for k, v in RATIO_NAMES.items()}
CM_RATIOS = {k: Endpoint(MARKET, 'cm_' + v.operation, v.path) for k, v in RATIOS.items()}

OPEN_INTEREST = Endpoint(MARKET, 'open_interest', '/fapi/v1/openInterest')
PUBLIC_TRADES = Endpoint(MARKET, 'trades', '/fapi/v1/trades')
SPOT_TRADES = Endpoint(MARKET, 'spot_trades', '/api/v3/trades')
DEPTH = Endpoint(MARKET, 'depth', '/fapi/v1/depth')
SPOT_DEPTH = Endpoint(MARKET, 'spot_depth', '/api/v3/depth')
SPOT_INFO = Endpoint(MARKET, 'spot_exchange_info', '/api/v3/exchangeInfo')
SPOT_TICKER = Endpoint(MARKET, 'spot_ticker', '/api/v3/ticker/24hr')
SPOT_BARS = Endpoint(MARKET, 'spot_bars', '/api/v3/klines')
SPOT_ACCOUNT = Endpoint(ACCOUNT, 'spot_account', '/api/v3/account')
SPOT_ORDER = Endpoint(TRADE, 'spot_order', '/api/v3/order')
SPOT_ORDER_LIST = Endpoint(TRADE, 'spot_order_list', '/api/v3/orderList')
SPOT_OPEN = Endpoint(TRADE, 'spot_open', '/api/v3/openOrders')
SPOT_OPEN_LISTS = Endpoint(TRADE, 'spot_open_lists', '/api/v3/openOrderList')
SPOT_HISTORY = Endpoint(TRADE, 'spot_history', '/api/v3/allOrders')
SPOT_LIST_HISTORY = Endpoint(TRADE, 'spot_list_history', '/api/v3/allOrderList')
SPOT_FILLS = Endpoint(TRADE, 'spot_fills', '/api/v3/myTrades')
SPOT_PLACE = Endpoint(TRADE, 'spot_place', '/api/v3/order', 'POST')
SPOT_TEST = Endpoint(TRADE, 'spot_test', '/api/v3/order/test', 'POST')
SPOT_OCO = Endpoint(TRADE, 'spot_oco', '/api/v3/orderList/oco', 'POST')
SPOT_OPO = Endpoint(TRADE, 'spot_opo', '/api/v3/orderList/opo', 'POST')
SPOT_OPOCO = Endpoint(TRADE, 'spot_opoco', '/api/v3/orderList/opoco', 'POST')
SPOT_OTO = Endpoint(TRADE, 'spot_oto', '/api/v3/orderList/oto', 'POST')
SPOT_OTOCO = Endpoint(TRADE, 'spot_otoco', '/api/v3/orderList/otoco', 'POST')
SPOT_AMEND = Endpoint(TRADE, 'spot_amend', '/api/v3/order/amend/keepPriority', 'PUT')
SPOT_CANCEL_ALL = Endpoint(TRADE, 'spot_cancel_all', '/api/v3/openOrders', 'DELETE')
SPOT_CANCEL = Endpoint(TRADE, 'spot_cancel', '/api/v3/order', 'DELETE')
SPOT_CANCEL_LIST = Endpoint(TRADE, 'spot_cancel_list', '/api/v3/orderList', 'DELETE')

FUNDING = Endpoint(MARKET, 'funding_rate_history', '/fapi/v1/fundingRate')
CANDLES = Endpoint(MARKET, 'klines', '/fapi/v1/klines')
INFO = Endpoint(MARKET, 'exchange_information', '/fapi/v1/exchangeInfo')
MARK = Endpoint(MARKET, 'mark_price', '/fapi/v1/premiumIndex')
PRICE = Endpoint(MARKET, 'symbol_price_ticker_v2', '/fapi/v2/ticker/price')
BOOK = Endpoint(MARKET, 'symbol_order_book_ticker', '/fapi/v1/ticker/bookTicker')
UM_MODE = Endpoint(ACCOUNT, 'get_current_position_mode', '/fapi/v1/positionSide/dual')
CONFIG = Endpoint(ACCOUNT, 'futures_account_configuration', '/fapi/v1/accountConfig')
FEES = Endpoint(ACCOUNT, 'fees', '/fapi/v1/commissionRate')
SPOT_FEES = Endpoint(ACCOUNT, 'spot_fees', '/api/v3/account/commission')
BALANCE = Endpoint(ACCOUNT, 'futures_account_balance_v3', '/fapi/v3/balance')
BRACKETS = Endpoint(ACCOUNT, 'leverage_brackets', '/fapi/v1/leverageBracket')
CM_BRACKETS = Endpoint(ACCOUNT, 'cm_leverage_brackets', '/dapi/v2/leverageBracket')
SYMBOL = Endpoint(ACCOUNT, 'symbol_configuration', '/fapi/v1/symbolConfig')
INCOME = Endpoint(ACCOUNT, 'get_income_history', '/fapi/v1/income')
POSITIONS = Endpoint(TRADE, 'position_information_v3', '/fapi/v3/positionRisk')
PENDING = Endpoint(TRADE, 'current_all_open_orders', '/fapi/v1/openOrders')
ALGOS = Endpoint(TRADE, 'current_all_algo_open_orders', '/fapi/v1/openAlgoOrders')
ORDER = Endpoint(TRADE, 'query_order', '/fapi/v1/order')
ORDERS = Endpoint(TRADE, 'all_orders', '/fapi/v1/allOrders')
ALGO_HISTORY = Endpoint(TRADE, 'all_algo_orders', '/fapi/v1/allAlgoOrders')
ALGO = Endpoint(TRADE, 'query_algo_order', '/fapi/v1/algoOrder')
FILLS = Endpoint(TRADE, 'account_trade_list', '/fapi/v1/userTrades')
PLACE = Endpoint(TRADE, 'new_order', '/fapi/v1/order', 'POST')
FUTURES_TEST = Endpoint(TRADE, 'test_order', '/fapi/v1/order/test', 'POST')
BATCH = Endpoint(TRADE, 'place_multiple_orders', '/fapi/v1/batchOrders', 'POST')
PROTECT = Endpoint(TRADE, 'new_algo_order', '/fapi/v1/algoOrder', 'POST')
AMEND_BATCH = Endpoint(TRADE, 'modify_multiple_orders', '/fapi/v1/batchOrders', 'PUT')
AMEND = Endpoint(TRADE, 'modify_order', '/fapi/v1/order', 'PUT')
CANCEL = Endpoint(TRADE, 'cancel_order', '/fapi/v1/order', 'DELETE')
CANCEL_BATCH = Endpoint(TRADE, 'cancel_multiple_orders', '/fapi/v1/batchOrders', 'DELETE')
CANCEL_ALGO = Endpoint(TRADE, 'cancel_algo_order', '/fapi/v1/algoOrder', 'DELETE')
SET_LEVERAGE = Endpoint(ACCOUNT, 'set_leverage', '/fapi/v1/leverage', 'POST')
ADJUST_MARGIN = Endpoint(ACCOUNT, 'adjust_isolated_margin', '/fapi/v1/positionMargin', 'POST')
SET_MARGIN = Endpoint(ACCOUNT, 'set_margin_mode', '/fapi/v1/marginType', 'POST')
SET_POSITION_MODE = Endpoint(ACCOUNT, 'set_position_mode', '/fapi/v1/positionSide/dual', 'POST')
CANCEL_ALL = Endpoint(TRADE, 'cancel_all_open_orders', '/fapi/v1/allOpenOrders', 'DELETE')
CANCEL_ALL_ALGOS = Endpoint(
    TRADE, 'cancel_all_algo_open_orders', '/fapi/v1/algoOpenOrders', 'DELETE'
)
CM_INFO = Endpoint(MARKET, 'cm_info', '/dapi/v1/exchangeInfo')
CM_DEPTH = Endpoint(MARKET, 'cm_depth', '/dapi/v1/depth')
CM_TRADES = Endpoint(MARKET, 'cm_trades', '/dapi/v1/trades')
CM_BARS = Endpoint(MARKET, 'cm_bars', '/dapi/v1/klines')
CM_OPEN_INTEREST = Endpoint(MARKET, 'cm_open_interest', '/dapi/v1/openInterest')
CM_MARK = Endpoint(MARKET, 'cm_mark', '/dapi/v1/premiumIndex')
CM_PRICE = Endpoint(MARKET, 'cm_price', '/dapi/v1/ticker/price')
CM_FUNDING = Endpoint(MARKET, 'cm_funding', '/dapi/v1/fundingRate')
CM_ACCOUNT = Endpoint(ACCOUNT, 'cm_account', '/dapi/v1/account')
CM_MODE = Endpoint(ACCOUNT, 'cm_mode', '/dapi/v1/positionSide/dual')
CM_BALANCE = Endpoint(ACCOUNT, 'cm_balance', '/dapi/v1/balance')
CM_FEES = Endpoint(ACCOUNT, 'cm_fees', '/dapi/v1/commissionRate')
CM_POSITIONS = Endpoint(TRADE, 'cm_positions', '/dapi/v1/positionRisk')
CM_FILLS = Endpoint(TRADE, 'cm_fills', '/dapi/v1/userTrades')
CM_ORDER = Endpoint(TRADE, 'cm_order', '/dapi/v1/order')
CM_PENDING = Endpoint(TRADE, 'cm_pending', '/dapi/v1/openOrders')
CM_ALGOS = Endpoint(TRADE, 'cm_algos', '/dapi/v1/openAlgoOrders')
CM_ALGO = Endpoint(TRADE, 'cm_algo', '/dapi/v1/algoOrder')
CM_ORDERS = Endpoint(TRADE, 'cm_orders', '/dapi/v1/allOrders')
CM_ALGO_HISTORY = Endpoint(TRADE, 'cm_algo_history', '/dapi/v1/allAlgoOrders')
CM_INCOME = Endpoint(ACCOUNT, 'cm_income', '/dapi/v1/income')
CM_PROTECT = Endpoint(TRADE, 'cm_protect', '/dapi/v1/algoOrder', 'POST')
CM_CANCEL_ALGO = Endpoint(TRADE, 'cm_cancel_algo', '/dapi/v1/algoOrder', 'DELETE')
CM_BATCH = Endpoint(TRADE, 'cm_batch', '/dapi/v1/batchOrders', 'POST')
CM_AMEND = Endpoint(TRADE, 'cm_amend', '/dapi/v1/order', 'PUT')
CM_AMEND_BATCH = Endpoint(TRADE, 'cm_amend_batch', '/dapi/v1/batchOrders', 'PUT')
CM_CANCEL_BATCH = Endpoint(TRADE, 'cm_cancel_batch', '/dapi/v1/batchOrders', 'DELETE')
CM_CANCEL_ALL = Endpoint(TRADE, 'cm_cancel_all', '/dapi/v1/allOpenOrders', 'DELETE')
CM_CANCEL_ALL_ALGOS = Endpoint(TRADE, 'cm_cancel_all_algos', '/dapi/v1/algoOpenOrders', 'DELETE')
CM_PLACE = Endpoint(TRADE, 'cm_place', '/dapi/v1/order', 'POST')
CM_CANCEL = Endpoint(TRADE, 'cm_cancel', '/dapi/v1/order', 'DELETE')
OPT_INFO = Endpoint(MARKET, 'opt_info', '/eapi/v1/exchangeInfo')
OPT_BOOK = Endpoint(MARKET, 'opt_book', '/eapi/v1/depth')
OPT_TRADES = Endpoint(MARKET, 'opt_trades', '/eapi/v1/trades')
OPT_MARK = Endpoint(MARKET, 'opt_mark', '/eapi/v1/mark')
OPT_INDEX = Endpoint(MARKET, 'opt_index', '/eapi/v1/index')
OPT_INTEREST = Endpoint(MARKET, 'opt_interest', '/eapi/v1/openInterest')
OPT_BARS = Endpoint(MARKET, 'opt_bars', '/eapi/v1/klines')
OPT_TICKER = Endpoint(MARKET, 'opt_ticker', '/eapi/v1/ticker')
OPT_POSITIONS = Endpoint(TRADE, 'opt_positions', '/eapi/v1/position')
OPT_BALANCE = Endpoint(ACCOUNT, 'opt_balance', '/eapi/v1/marginAccount')
OPT_HISTORY = Endpoint(TRADE, 'opt_history', '/eapi/v1/historyOrders')
OPT_BILLS = Endpoint(ACCOUNT, 'opt_bills', '/eapi/v1/bill')
OPT_FILLS = Endpoint(TRADE, 'opt_fills', '/eapi/v1/userTrades')
OPT_ORDER = Endpoint(TRADE, 'opt_order', '/eapi/v1/order')
OPT_OPEN = Endpoint(TRADE, 'opt_open', '/eapi/v1/openOrders')
OPT_FEES = Endpoint(ACCOUNT, 'opt_fees', '/eapi/v1/commission')
OPT_PLACE = Endpoint(TRADE, 'opt_place', '/eapi/v1/order', 'POST')
OPT_CANCEL = Endpoint(TRADE, 'opt_cancel', '/eapi/v1/order', 'DELETE')
OPT_BATCH = Endpoint(TRADE, 'opt_batch', '/eapi/v1/batchOrders', 'POST')
OPT_CANCEL_BATCH = Endpoint(TRADE, 'opt_cancel_batch', '/eapi/v1/batchOrders', 'DELETE')
OPT_CANCEL_ALL = Endpoint(TRADE, 'opt_cancel_all', '/eapi/v1/allOpenOrders', 'DELETE')
# Both tests use the same signed field checks as their placement counterparts.
ORDER_TESTS = {SPOT_TEST: SPOT_PLACE, FUTURES_TEST: PLACE}
EXEC_TWAP = Endpoint(TRADE, 'create_twap', '/sapi/v1/algo/futures/newOrderTwap', 'POST')
EXEC_STOP = Endpoint(TRADE, 'stop_strategy', '/sapi/v1/algo/futures/order', 'DELETE')
WRITES = (
    EXEC_TWAP,
    EXEC_STOP,
    *ORDER_TESTS,
    OPT_CANCEL_ALL,
    OPT_BATCH,
    OPT_CANCEL_BATCH,
    OPT_PLACE,
    OPT_CANCEL,
    CM_PROTECT,
    CM_CANCEL_ALGO,
    CM_BATCH,
    CM_AMEND,
    CM_AMEND_BATCH,
    CM_CANCEL_BATCH,
    CM_CANCEL_ALL,
    CM_CANCEL_ALL_ALGOS,
    CM_PLACE,
    CM_CANCEL,
    SPOT_PLACE,
    SPOT_OCO,
    SPOT_OPO,
    SPOT_OPOCO,
    SPOT_OTO,
    SPOT_OTOCO,
    SPOT_CANCEL,
    SPOT_CANCEL_LIST,
    SPOT_CANCEL_ALL,
    SPOT_AMEND,
    CANCEL_ALL,
    CANCEL_ALL_ALGOS,
    SET_POSITION_MODE,
    ADJUST_MARGIN,
    SET_MARGIN,
    SET_LEVERAGE,
    PLACE,
    BATCH,
    PROTECT,
    AMEND_BATCH,
    AMEND,
    CANCEL,
    CANCEL_BATCH,
    CANCEL_ALGO,
)
EXEC_OPEN = Endpoint(TRADE, 'strategy_open', '/sapi/v1/algo/futures/openOrders')
EXEC_HISTORY = Endpoint(TRADE, 'strategy_history', '/sapi/v1/algo/futures/historicalOrders')
EXEC_ORDERS = Endpoint(TRADE, 'strategy_children', '/sapi/v1/algo/futures/subOrders')
KEY = Endpoint(PERMISSIONS, 'get_api_key_permission', '/sapi/v1/account/apiRestrictions')


def unique(pairs: list[tuple[str, object]]) -> Row:
    result: Row = {}
    for key, value in pairs:
        if key in result:
            raise ValueError('Binance 响应包含重复字段')
        result[key] = value
    return result


def invalid_constant(_value: str) -> None:
    raise ValueError('Binance 响应包含非有限数值')


@dataclass(frozen=True, repr=False)
class Reply:
    status: int
    data: object


class NotSentError(ValueError):
    """Request rejected locally before any network operation."""


def validate_wire(expected: Row, params: dict[str, list[str]]) -> None:
    """Fail closed if encoding changes a signed field, type or unit."""
    if any(len(v) != 1 for v in params.values()):
        raise ValueError('Binance 重复的请求字段')
    actual = {k: v[0] for k, v in params.items() if k not in ('signature', 'timestamp')}
    allowed = {}
    for key, value in expected.items():
        head, *tail = key.split('_')
        name = head + ''.join(word.capitalize() for word in tail)
        allowed[name] = (
            json.dumps(value, separators=(',', ':')) if isinstance(value, list) else str(value)
        )
    if allowed != actual:
        raise ValueError('Binance 序列化结果不一致')


READS = (
    EXEC_OPEN,
    EXEC_HISTORY,
    EXEC_ORDERS,
    *RATIOS.values(),
    *CM_RATIOS.values(),
    OPT_INFO,
    OPT_BOOK,
    OPT_TRADES,
    OPT_MARK,
    OPT_INDEX,
    OPT_INTEREST,
    OPT_BARS,
    OPT_TICKER,
    OPT_POSITIONS,
    OPT_BALANCE,
    OPT_FILLS,
    OPT_HISTORY,
    OPT_BILLS,
    OPT_ORDER,
    OPT_OPEN,
    OPT_FEES,
    CM_INFO,
    CM_DEPTH,
    CM_TRADES,
    CM_BARS,
    CM_OPEN_INTEREST,
    CM_MARK,
    CM_PRICE,
    CM_FUNDING,
    CM_ACCOUNT,
    CM_MODE,
    CM_BALANCE,
    CM_FEES,
    CM_POSITIONS,
    CM_FILLS,
    CM_ORDER,
    CM_PENDING,
    CM_ALGOS,
    CM_ALGO,
    CM_ORDERS,
    CM_ALGO_HISTORY,
    CM_INCOME,
    OPEN_INTEREST,
    PUBLIC_TRADES,
    SPOT_TRADES,
    DEPTH,
    SPOT_DEPTH,
    SPOT_INFO,
    SPOT_TICKER,
    SPOT_BARS,
    SPOT_ACCOUNT,
    SPOT_ORDER,
    SPOT_ORDER_LIST,
    SPOT_OPEN,
    SPOT_OPEN_LISTS,
    SPOT_FILLS,
    SPOT_HISTORY,
    SPOT_LIST_HISTORY,
    FUNDING,
    CANDLES,
    INFO,
    MARK,
    PRICE,
    BOOK,
    CONFIG,
    UM_MODE,
    FEES,
    SPOT_FEES,
    BALANCE,
    SYMBOL,
    BRACKETS,
    CM_BRACKETS,
    INCOME,
    POSITIONS,
    PENDING,
    ALGOS,
    ORDER,
    ORDERS,
    ALGO_HISTORY,
    ALGO,
    FILLS,
    KEY,
)
WORKING_FIELDS = {
    'symbol',
    'working_type',
    'working_quantity',
    'working_price',
    'working_side',
    'working_client_order_id',
    'list_client_order_id',
    'pending_side',
    'new_order_resp_type',
}
SINGLE_EXIT = WORKING_FIELDS | {'pending_type', 'pending_stop_price', 'pending_client_order_id'}
DUAL_EXIT = WORKING_FIELDS | {
    f'pending_{level}_{field}'
    for level in ('above', 'below')
    for field in ('type', 'stop_price', 'client_order_id')
}
REQUIRED = {
    SPOT_OCO: {'symbol', 'list_client_order_id', 'side', 'quantity', 'new_order_resp_type'}
    | {
        f'{level}_{field}'
        for level in ('above', 'below')
        for field in ('type', 'stop_price', 'client_order_id')
    },
    SPOT_OPO: SINGLE_EXIT,
    SPOT_OPOCO: DUAL_EXIT,
    SPOT_OTO: SINGLE_EXIT | {'pending_quantity'},
    SPOT_OTOCO: DUAL_EXIT | {'pending_quantity'},
    OPT_PLACE: {'symbol', 'type', 'price', 'quantity', 'side', 'client_order_id'},
    OPT_CANCEL: {'symbol', 'order_id'},
    OPT_CANCEL_ALL: {'symbol'},
    OPT_BATCH: {'orders'},
    OPT_CANCEL_BATCH: {'symbol', 'order_ids'},
    EXEC_TWAP: {'symbol', 'side', 'quantity', 'duration', 'position_side', 'client_algo_id'},
    EXEC_STOP: {'algo_id'},
    CM_CANCEL_ALGO: {'algo_id'},
    CM_BATCH: {'batch_orders'},
    CM_AMEND: {'symbol', 'order_id', 'price', 'quantity', 'side'},
    CM_AMEND_BATCH: {'batch_orders'},
    CM_CANCEL_BATCH: {'symbol', 'order_id_list'},
    CM_CANCEL_ALL: {'symbol'},
    CM_CANCEL_ALL_ALGOS: {'symbol'},
    CM_PLACE: {'symbol', 'side', 'type', 'position_side', 'quantity', 'new_client_order_id'},
    CM_CANCEL: {'symbol', 'order_id'},
    SPOT_PLACE: {'symbol', 'side', 'type', 'new_client_order_id', 'new_order_resp_type'},
    SPOT_CANCEL: {'symbol', 'order_id'},
    SPOT_CANCEL_LIST: {'symbol', 'order_list_id', 'list_client_order_id'},
    SPOT_CANCEL_ALL: {'symbol'},
    SPOT_AMEND: {'symbol', 'order_id', 'new_qty', 'new_client_order_id'},
    CANCEL_ALL: {'symbol'},
    CANCEL_ALL_ALGOS: {'symbol'},
    SET_POSITION_MODE: {'dual_side_position'},
    ADJUST_MARGIN: {'symbol', 'position_side', 'amount', 'type'},
    SET_MARGIN: {'symbol', 'margin_type'},
    SET_LEVERAGE: {'symbol', 'leverage'},
    PLACE: {'symbol', 'side', 'type', 'position_side', 'quantity', 'new_client_order_id'},
    BATCH: {'batch_orders'},
    CANCEL: {'symbol', 'order_id'},
    CANCEL_BATCH: {'symbol', 'order_id_list'},
    CANCEL_ALGO: {'algo_id'},
    AMEND_BATCH: {'batch_orders'},
    AMEND: {'symbol', 'order_id', 'price', 'quantity', 'side'},
    PROTECT: {
        'symbol',
        'side',
        'type',
        'position_side',
        'quantity',
        'algo_type',
        'trigger_price',
        'client_algo_id',
        'working_type',
    },
}


REQUIRED[CM_PROTECT] = REQUIRED[PROTECT]


def encode(params: Row) -> str:
    fields: dict[str, str] = {}
    for key, value in params.items():
        first, *rest = key.split('_')
        name = first + ''.join(word.capitalize() for word in rest)
        if name in fields or name in {'signature', 'timestamp'}:
            raise NotSentError('重复或保留的请求字段')
        fields[name] = (
            json.dumps(value, separators=(',', ':')) if isinstance(value, list) else str(value)
        )
    return urlencode(fields)


def check_deadline(value: object) -> None:
    if (
        type(value) is not int
        or value % 1000
        or value <= time.time_ns() // 1_000_000 + 600_000
        or value >= 253402300799000
    ):
        raise NotSentError(
            'GTD requires whole seconds more than 600 seconds ahead, in milliseconds'
        )


def require_fields(endpoint: Endpoint, params: Row) -> None:
    if endpoint in (PLACE, FUTURES_TEST) and (
        params.get('time_in_force') == 'GTD' or 'good_till_date' in params
    ):
        if params.get('type') != 'LIMIT' or params.get('time_in_force') != 'GTD':
            raise NotSentError('GTD requires a limit order')
        check_deadline(params.get('good_till_date'))
    if endpoint in WRITES:
        required = REQUIRED[ORDER_TESTS.get(endpoint, endpoint)]
        if endpoint in (PROTECT, CM_PROTECT) and params.get('type') == 'TRAILING_STOP_MARKET':
            required = (required - {'trigger_price'}) | {'callback_rate'}
            if 'trigger_price' in params:
                raise NotSentError('Unexpected fixed trigger for trailing order')
        if not required.issubset(params):
            raise NotSentError('Binance 请求缺少字段')
    if endpoint in (SPOT_PLACE, SPOT_TEST) and (
        ('quantity' in params) == ('quote_order_qty' in params)
    ):
        raise NotSentError('Specify one native spot size')


async def request(endpoint: Endpoint, auth: BinanceAuth | None = None, **params: object) -> Reply:
    if endpoint not in (*READS, *WRITES) or (endpoint.api == MARKET) != (auth is None):
        raise NotSentError('Binance 请求与凭据不匹配')
    require_fields(endpoint, params)
    root = (
        OPTIONS
        if endpoint.path.startswith('/eapi/')
        else COIN
        if endpoint.path.startswith('/dapi/') or endpoint in CM_RATIOS.values()
        else WALLET
        if endpoint.path.startswith(('/api/v3/', '/sapi/'))
        else FUTURES
    )
    headers: dict[str, str] = {}
    query = encode(params)
    if endpoint in WRITES:
        try:
            validate_wire(params, parse_qs(query, keep_blank_values=True, strict_parsing=True))
        except ValueError:
            raise NotSentError('Binance 请求发出前校验失败') from None
    signature = ''
    if auth:
        headers['X-MBX-APIKEY'] = auth.key
        query += ('&' if query else '') + f'timestamp={time.time_ns() // 1_000_000}'
        signature = hmac.digest(auth.secret.encode(), query.encode(), 'sha256').hex()
        query += '&signature=' + signature
    url = root + endpoint.path + ('?' + query if query else '')
    try:
        response = await transport.send(endpoint.method, url, headers)
        data = json.loads(
            response.content,
            object_pairs_hook=unique,
            parse_constant=invalid_constant,
            parse_float=str
            if endpoint in (ADJUST_MARGIN, BRACKETS, CM_BRACKETS) or root == OPTIONS
            else float,
        )
        if auth:
            body = json.dumps(data, ensure_ascii=False)
            for secret in (auth.key, auth.secret, signature):
                quoted = json.dumps(secret, ensure_ascii=False)
                if quoted in body or (len(secret) >= 8 and quoted[1:-1] in body):
                    raise ValueError('拒绝含凭据的响应')
        return Reply(response.status, data)
    except Exception:
        raise ValueError('Binance 请求失败或响应无法核实') from None


async def get(endpoint: Endpoint, auth: BinanceAuth | None = None, **params: object) -> object:
    if endpoint.method != 'GET':
        raise ValueError('只读查询必须使用 GET')
    result = await request(endpoint, auth, **params)
    if result.status != 200 or (isinstance(result.data, dict) and 'code' in result.data):
        raise ValueError('Binance 拒绝查询或响应异常')
    return result.data


def row(value: object, symbol: str | None = None) -> Row:
    if not isinstance(value, dict) or not value or (symbol and value.get('symbol') != symbol):
        raise ValueError('Binance 响应缺失或合约不符')
    return value


def rows(value: object, symbol: str | None = None) -> list[Row]:
    if not isinstance(value, list) or any(not isinstance(item, dict) for item in value):
        raise ValueError('Binance 列表响应无效')
    return [row(item, symbol) for item in value]
