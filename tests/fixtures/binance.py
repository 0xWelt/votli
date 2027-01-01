"""Exercise the native REST adapters at their transport boundary."""

import json
import time
from collections import deque
from dataclasses import dataclass, field
from urllib.parse import parse_qs, urlsplit

import pytest

from votli.core import transport


@dataclass
class Exchange:
    calls: list[tuple[str, str, dict[str, str]]] = field(default_factory=list)
    responses: deque[tuple[int, object]] = field(default_factory=deque)
    keys: list[str | None] = field(default_factory=list)
    urls: list[str] = field(default_factory=list)

    def respond(self, *responses: object, status: int = 200) -> None:
        self.responses.extend((status, value) for value in responses)

    def install(self, patch: pytest.MonkeyPatch) -> None:

        async def send(
            method: str, url: str, headers: dict[str, str], body: bytes = b''
        ) -> transport.Response:
            assert not body
            parsed = urlsplit(url)
            args = parse_qs(parsed.query, strict_parsing=True)
            assert all(len(values) == 1 for values in args.values())
            self.calls.append((method, parsed.path, {k: v[0] for k, v in args.items()}))
            self.urls.append(url)
            self.keys.append(headers.get('X-MBX-APIKEY'))
            if not self.responses:
                pytest.fail('unexpected exchange request')
            status, data = self.responses.popleft()
            if isinstance(data, BaseException):
                raise data
            return transport.Response(
                status, data if isinstance(data, bytes) else json.dumps(data).encode()
            )

        patch.setattr(transport, 'send', send)


def product(symbol: str = 'BTCUSDT', **overrides: object) -> dict[str, object]:
    return {
        'symbol': symbol,
        'pair': symbol,
        'baseAsset': symbol[:-4],
        'quoteAsset': 'USDT',
        'marginAsset': 'USDT',
        'underlyingType': 'COIN',
        'contractType': 'PERPETUAL',
        'status': 'TRADING',
        'onboardDate': 1600000000000,
        'deliveryDate': 4133404800000,
        'orderTypes': ['LIMIT', 'MARKET', 'STOP_MARKET', 'TAKE_PROFIT_MARKET'],
        'timeInForce': ['GTC', 'IOC', 'FOK'],
        'filters': [
            {
                'filterType': 'PRICE_FILTER',
                'tickSize': '0.1',
                'minPrice': '1',
                'maxPrice': '2000000',
            },
            {'filterType': 'LOT_SIZE', 'stepSize': '0.001', 'minQty': '0.001', 'maxQty': '1000'},
            {
                'filterType': 'MARKET_LOT_SIZE',
                'stepSize': '0.001',
                'minQty': '0.001',
                'maxQty': '120',
            },
            {'filterType': 'MIN_NOTIONAL', 'notional': '50'},
        ],
    } | overrides


def quote(symbol: str = 'BTCUSDT', **fields: object) -> dict[str, object]:
    return {'symbol': symbol, 'time': time.time_ns() // 1_000_000, **fields}


SYMBOL = 'BTCUSDT'
STAMP = 1760000000000
MARGIN = [{'symbol': SYMBOL, 'marginType': 'CROSSED', 'leverage': 4}]
POSITION = {
    'symbol': SYMBOL,
    'positionSide': 'SHORT',
    'positionAmt': '-0.007',
    'entryPrice': '91000.5',
    'markPrice': '90000',
    'unRealizedProfit': '7.0035',
    'marginAsset': 'USDT',
}
ORDER = {
    'symbol': SYMBOL,
    'orderId': 123,
    'clientOrderId': 'open.123',
    'status': 'NEW',
    'side': 'SELL',
    'positionSide': 'SHORT',
    'type': 'LIMIT',
    'origType': 'LIMIT',
    'origQty': '0.005',
    'executedQty': '0',
    'price': '95000',
    'avgPrice': '0',
    'updateTime': STAMP,
    'closePosition': False,
    'reduceOnly': False,
    'priceProtect': False,
    'priceMatch': 'NONE',
    'timeInForce': 'GTC',
    'selfTradePreventionMode': 'EXPIRE_TAKER',
}
ALGO = {
    'symbol': SYMBOL,
    'algoId': 456,
    'clientAlgoId': 'c-456',
    'algoType': 'CONDITIONAL',
    'algoStatus': 'NEW',
    'side': 'BUY',
    'positionSide': 'SHORT',
    'orderType': 'STOP_MARKET',
    'quantity': '0.002',
    'triggerPrice': '100000',
    'price': '0',
    'workingType': 'MARK_PRICE',
    'updateTime': STAMP,
    'closePosition': False,
    'priceProtect': False,
    'reduceOnly': False,
    'actualOrderId': '',
    'tpTriggerPrice': '0.000',
    'slTriggerPrice': '0.000',
}
FILL = {
    'symbol': SYMBOL,
    'orderId': 123,
    'id': 41,
    'qty': '0.001',
    'price': '94500.1',
    'time': STAMP,
    'commission': '0.005',
    'commissionAsset': 'USDT',
    'realizedPnl': '-0.007',
    'side': 'BUY',
    'positionSide': 'SHORT',
}
BILL = {
    'symbol': SYMBOL,
    'tranId': 241,
    'tradeId': '41',
    'incomeType': 'COMMISSION',
    'time': STAMP,
    'income': '-0.005',
    'asset': 'USDT',
    'info': 'never expose',
}


def depth(n: int = 5, mid: int = 95000) -> dict[str, object]:
    return {
        'E': time.time_ns() // 1_000_000,
        'lastUpdateId': 17,
        'bids': [[str(mid - v), '1'] for v in range(1, n + 1)],
        'asks': [[str(mid + v), '1'] for v in range(1, n + 1)],
    }
