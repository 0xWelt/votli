"""One HTTPS request per operation, without redirects or retries."""

import base64
import hmac
import json
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING
from urllib.parse import urlencode

from votli.auth.profiles import credential
from votli.core import transport as http
from votli.core.errors import RejectedError
from votli.core.transport import Network
from votli.exchanges.okx.order import INSTRUMENT


if TYPE_CHECKING:
    from votli.core.values import Row


HOST = 'openapi.okx.com'
ORIGIN = 'https://' + HOST
NETWORK = Network(frozenset({HOST}), account='okx')
OPTION_SUMMARY = '/api/v5/public/opt-summary'
OPTION_BANDS = '/api/v5/public/instrument-tick-bands'
INSTRUMENTS = '/api/v5/public/instruments'
PRODUCT = f'{INSTRUMENTS}?instType=SWAP&instId={INSTRUMENT}'
BOOK = '/api/v5/market/books'
OPEN_INTEREST = '/api/v5/public/open-interest'
TIERS = '/api/v5/public/position-tiers'
PUBLIC_TRADES = '/api/v5/market/trades'
TICKER = '/api/v5/market/ticker'
POSITIONS = '/api/v5/account/positions'
ADJUST_MARGIN = '/api/v5/account/position/margin-balance'
MAX_SIZE = '/api/v5/account/max-size'
GREEKS = '/api/v5/account/greeks'
FEES = '/api/v5/account/trade-fee'
BALANCE = '/api/v5/account/balance'
PENDING = '/api/v5/trade/orders-pending'
ALGOS = '/api/v5/trade/orders-algo-pending'
ALGO = '/api/v5/trade/order-algo'
AMEND_ALGO = '/api/v5/trade/amend-algos'
CANCEL_ALGO = '/api/v5/trade/cancel-algos'
FUNDING = '/api/v5/public/funding-rate'
FUNDING_HISTORY = '/api/v5/public/funding-rate-history'
INDEX = '/api/v5/market/index-tickers'
MARK = '/api/v5/public/mark-price'
ORDER_HISTORY = '/api/v5/trade/orders-history'
ALGO_HISTORY = '/api/v5/trade/orders-algo-history'
FILL_HISTORY = '/api/v5/trade/fills-history'
SPOT_BILLS = '/api/v5/account/bills'
BILLS = '/api/v5/account/bills-archive'
CYCLES = '/api/v5/account/positions-history'
FILLS = '/api/v5/trade/fills'
BATCH = '/api/v5/trade/batch-orders'
CANCEL = '/api/v5/trade/cancel-order'
CANCEL_BATCH = '/api/v5/trade/cancel-batch-orders'
AMEND_BATCH = '/api/v5/trade/amend-batch-orders'
AMEND = '/api/v5/trade/amend-order'
LEVERAGE = '/api/v5/account/leverage-info'
SET_POSITION_MODE = '/api/v5/account/set-position-mode'
SET_LEVERAGE = '/api/v5/account/set-leverage'
CONFIG = '/api/v5/account/config'
ORDER = '/api/v5/trade/order'
PRECHECK = '/api/v5/trade/order-precheck'
# Timeouts, system errors, repeated requests and the dual-use 51412 code
# cannot establish whether the requested change took effect.
UNCERTAIN = {'50004', '50026', '50042', '51054', '51149', '51412'}


@dataclass(frozen=True, repr=False)
class Auth:
    key: str
    secret: str
    passphrase: str

    def __post_init__(self) -> None:
        if not all(re.fullmatch(r'[!-~]+', s) for s in (self.key, self.secret, self.passphrase)):
            raise ValueError('凭据为空或含不支持的字符')

    def sign(self, message: bytes) -> str:
        return base64.b64encode(hmac.digest(self.secret.encode(), message, 'sha256')).decode()

    def headers(self, method: str, path: str, body: bytes) -> dict[str, str]:
        timestamp = datetime.now(UTC).isoformat(timespec='milliseconds').replace('+00:00', 'Z')
        message = (timestamp + method + path).encode() + body
        return {
            'OK-ACCESS-KEY': self.key,
            'OK-ACCESS-SIGN': self.sign(message),
            'OK-ACCESS-TIMESTAMP': timestamp,
            'OK-ACCESS-PASSPHRASE': self.passphrase,
        }


def account_permissions(value: object) -> str:
    if not isinstance(value, str):
        return 'unknown'
    permissions = [part.strip() for part in value.split(',')]
    if not set(permissions) <= {'read_only', 'trade', 'withdraw'}:
        return 'unknown'
    return ','.join(dict.fromkeys(permissions))


def credentials(label: str | None = None) -> Auth:
    return Auth(*credential('okx', label=label))


def code(value: object) -> str:
    if not isinstance(value, str) or not re.fullmatch(r'[0-9]{1,8}', value):
        raise ValueError('响应代码无效')
    return value


def redacted_receipt(data: Row, auth: Auth, signature: str) -> Row:
    """Copy only the exchange JSON. Keep authentication material out of diagnostics."""
    secrets = sorted((auth.key, auth.secret, auth.passphrase, signature), key=len, reverse=True)

    def scrub(text: str) -> str:
        for value in secrets:
            text = text.replace(value, '[REDACTED]')
        return text

    def clean(value: object) -> object:
        if isinstance(value, str):
            return scrub(value)
        if isinstance(value, list):
            return [clean(v) for v in value]
        if isinstance(value, dict):
            return fields(value)
        return value

    def fields(row: Row) -> Row:
        result: Row = {}
        for key, value in row.items():
            name = re.sub('[^a-z0-9]', '', key.lower())
            if name.startswith('okaccess') or name.removeprefix('okx') in {
                'headers',
                'requestheaders',
                'authorization',
                'apikey',
                'secretkey',
                'apipassphrase',
                'apisecretkey',
                'apisecret',
                'secret',
                'passphrase',
                'sign',
                'signature',
                'token',
            }:
                continue
            result[scrub(key)] = clean(value)
        return result

    return fields(data)


async def transport(
    path: str, auth: Auth | None, body: bytes = b'', *, receipt: Row | None = None
) -> Row:
    method = 'POST' if body else 'GET'
    headers = {'Content-Type': 'application/json'}
    if auth:
        headers.update(auth.headers(method, path, body))
    try:
        response = await http.send(method, ORIGIN + path, headers, body)
        if response.status != 200 and not body:
            raise RejectedError(f'HTTP {response.status}')
        data = json.loads(response.content)
        if not isinstance(data, dict) or not data:
            raise ValueError('响应格式错误')
        if body and auth and receipt is not None:
            safe = redacted_receipt(data, auth, headers['OK-ACCESS-SIGN'])
            # Reject non-JSON numbers and lone surrogates before emitting a CLI receipt.
            json.dumps(safe, ensure_ascii=False, allow_nan=False).encode()
            receipt.update(safe)
        if response.status != 200:
            raise ValueError('异常 HTTP 状态')
    except OSError, ValueError, TypeError, RecursionError:
        raise ValueError('HTTPS 请求失败或响应异常') from None
    return data


async def get(path: str, auth: Auth | None = None, **params: str) -> list[Row]:
    allowed = (
        {
            LEVERAGE,
            CONFIG,
            POSITIONS,
            MAX_SIZE,
            FEES,
            GREEKS,
            BALANCE,
            PENDING,
            FILLS,
            ORDER,
            ALGOS,
            ALGO,
            ORDER_HISTORY,
            ALGO_HISTORY,
            FILL_HISTORY,
            BILLS,
            SPOT_BILLS,
            CYCLES,
        }
        if auth
        else {
            INSTRUMENTS,
            OPTION_BANDS,
            OPTION_SUMMARY,
            BOOK,
            OPEN_INTEREST,
            TIERS,
            PUBLIC_TRADES,
            TICKER,
            MARK,
            INDEX,
            FUNDING,
            FUNDING_HISTORY,
        }
    )
    if path not in allowed:
        raise ValueError('查询权限不匹配')
    response = await transport(path + ('?' + urlencode(params) if params else ''), auth)
    overall = code(response.get('code'))
    if overall != '0':
        raise RejectedError(f'OKX code={overall}')
    rows = response.get('data')
    if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
        raise ValueError('查询结果格式异常')
    return rows


def one(rows: list[Row]) -> Row:
    if len(rows) != 1 or not rows[0]:
        raise ValueError('未获得唯一有效结果')
    return rows[0]


async def post(path: str, auth: Auth, orders: list[Row], *, receipt: Row) -> Row:
    if (
        path
        not in {
            ORDER,
            BATCH,
            CANCEL,
            CANCEL_BATCH,
            AMEND,
            AMEND_BATCH,
            ALGO,
            AMEND_ALGO,
            CANCEL_ALGO,
        }
        or not 1 <= len(orders) <= 20
    ):
        raise ValueError('无效的交易请求')
    batch = path in {BATCH, CANCEL_BATCH, AMEND_BATCH}
    if batch != (len(orders) > 1):
        raise ValueError('交易请求笔数不符')
    body = json.dumps(
        orders if batch or path == CANCEL_ALGO else orders[0], separators=(',', ':')
    ).encode()
    return await transport(path, auth, body, receipt=receipt)


def mask_unrelated(receipt: Row, orders: list[Row]) -> None:
    """Exclude rows that explicitly identify a different order, even on HTTP errors."""
    rows = receipt.get('data')
    if not isinstance(rows, list):
        return
    for key in ('clOrdId', 'ordId', 'algoClOrdId', 'algoId'):
        if key in orders[0]:
            expected = [o.get(key) for o in orders]
            for i, row in enumerate(rows):
                if isinstance(row, dict) and row.get(key) and row[key] not in expected:
                    rows[i] = '[REDACTED]'


def result(item: Row, rows: list[Row], overall: str, *, single: bool) -> Row:
    key = 'ordId' if 'ordId' in item else 'clOrdId'
    identifier = item[key]
    output: Row = {key: identifier, 'status': 'unknown', 'code': overall}
    matched = [row for row in rows if row.get(key) == identifier]
    if single and len(rows) == 1 and rows[0].get(key) in (None, ''):
        matched = rows  # A single rejection can lack the requested ID.
    if overall in UNCERTAIN or (single and overall == '2'):
        return output
    if single and not rows and overall not in ('0', '1', '2'):
        return output | {'status': 'rejected'}
    if len(matched) != 1 or (single and len(rows) != 1):
        return output
    return classify(output, key, matched[0], rows, overall)


def classify(output: Row, key: str, row: Row, rows: list[Row], overall: str) -> Row:
    identifier = output[key]
    try:
        detail = code(row.get('sCode'))
    except ValueError:
        return output
    output.update(code=overall, sCode=detail)
    if detail in UNCERTAIN:
        return output
    if detail != '0':
        if key == 'clOrdId' and row.get('ordId'):
            return output
        return output | {'status': 'rejected'}
    order_id = row.get('ordId')
    if (
        overall not in ('0', '2')
        or row.get(key) != identifier
        or not isinstance(order_id, str)
        or not re.fullmatch('[1-9][0-9]{0,31}', order_id)
        or sum(r.get('ordId') == order_id for r in rows) != 1
    ):
        return output
    return output | {'ordId': order_id, 'status': 'accepted'}


def consistent_batch(orders: list[Row], rows: list[Row], overall: str) -> bool:
    # Missing or repeated targets are already unknown individually. Keep the
    # other unique matches unless the envelope contradicts the entire batch.
    key = 'ordId' if 'ordId' in orders[0] else 'clOrdId'
    expected = [item[key] for item in orders]
    if len(rows) > len(orders) or any(row.get(key) not in expected for row in rows):
        return False
    if not rows or overall not in ('0', '1', '2'):
        return False
    success = any(row.get('sCode') == '0' for row in rows)
    failure = any(row.get('sCode') != '0' for row in rows)
    if overall == '0':
        return not failure
    if overall == '1':
        return not success
    return len(rows) < len(orders) or (success and failure)


def results(orders: list[Row], response: Row) -> list[Row]:
    rows = response.get('data')
    overall = code(response.get('code'))
    if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
        raise ValueError('回执格式异常')
    single = len(orders) == 1
    outcomes = [result(item, rows, overall, single=single) for item in orders]
    if not single and not consistent_batch(orders, rows, overall):
        for outcome in outcomes:
            outcome['status'] = 'unknown'
    return outcomes
