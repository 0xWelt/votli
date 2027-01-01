"""Native requests and receipts with intercepted REST transports only."""

import asyncio
import json
from typing import TYPE_CHECKING

import pytest

from votli.exchanges.binance import client as api
from votli.exchanges.binance import receipt
from votli.exchanges.binance.client import BinanceAuth
from votli.exchanges.binance.request import build

from tests.binance_fixtures import ALGO, ORDER, SYMBOL
from tests.helpers import FAKES


if TYPE_CHECKING:
    from votli.core.values import Row

    from tests.binance_fixtures import Exchange

AUTH = BinanceAuth(*FAKES[:2])
ENTRY: Row = {
    'instId': SYMBOL,
    'ordType': 'limit',
    'sz': '0.005',
    'px': '95000',
    'side': 'sell',
    'posSide': 'short',
    'clOrdId': 'open.123',
    'selfTradePreventionMode': 'EXPIRE_TAKER',
    'timeInForce': 'GTC',
}
SECOND: Row = ENTRY | {'clOrdId': 'open.234'}
TWO = ORDER | {'clientOrderId': 'open.234', 'orderId': 234}
STOP: Row = {
    'instId': SYMBOL,
    'ordType': 'conditional',
    'nativeType': 'STOP_MARKET',
    'side': 'buy',
    'posSide': 'short',
    'sz': '0.002',
    'slTriggerPx': '100000',
    'slTriggerPxType': 'mark',
    'algoClOrdId': 'c-456',
}
CANCEL: Row = {
    'instId': SYMBOL,
    'ordId': '123',
    'sourceClientId': 'open.123',
    'posSide': 'short',
    'side': 'sell',
    'sz': '0.005',
    'ordType': 'limit',
}
REMOVE: Row = {'instId': SYMBOL, 'algoId': '456', 'sourceClientId': 'c-456'}
AMEND: Row = CANCEL | {'newPx': '98000', 'newSz': '0.003'}
REJECT = {'code': -2019, 'msg': 'Margin is insufficient.'}
UNCERTAIN = {'code': -1007, 'msg': 'Unknown.'}


@pytest.mark.parametrize(
    ('action', 'items', 'endpoint', 'params'),
    [
        (
            'open',
            [ENTRY],
            api.PLACE,
            {
                'quantity': '0.005',
                'price': '95000',
                'positionSide': 'SHORT',
                'type': 'LIMIT',
                'side': 'SELL',
                'timeInForce': 'GTC',
                'selfTradePreventionMode': 'EXPIRE_TAKER',
                'newClientOrderId': 'open.123',
            },
        ),
        (
            'close',
            [ENTRY | {'ordType': 'market', 'side': 'buy'}],
            api.PLACE,
            {
                'quantity': '0.005',
                'positionSide': 'SHORT',
                'type': 'MARKET',
                'side': 'BUY',
                'newClientOrderId': 'open.123',
            },
        ),
        (
            'protect',
            [STOP],
            api.PROTECT,
            {
                'algoType': 'CONDITIONAL',
                'workingType': 'MARK_PRICE',
                'type': 'STOP_MARKET',
                'side': 'BUY',
                'positionSide': 'SHORT',
                'triggerPrice': '100000',
                'quantity': '0.002',
                'clientAlgoId': 'c-456',
            },
        ),
        (
            'amend',
            [AMEND],
            api.AMEND,
            {'orderId': '123', 'price': '98000', 'quantity': '0.003', 'side': 'SELL'},
        ),
        ('cancel', [CANCEL], api.CANCEL, {'orderId': '123'}),
        (
            'cancel',
            [CANCEL, CANCEL | {'ordId': '234'}],
            api.CANCEL_BATCH,
            {'orderIdList': '[123,234]'},
        ),
        ('cancel-algo', [REMOVE], api.CANCEL_ALGO, {'algoId': '456'}),
    ],
)
def test_signed_native(
    action: str,
    items: list[Row],
    endpoint: api.Endpoint,
    params: dict[str, str],
    exchange: Exchange,
) -> None:
    op, payload = build(action, items)
    assert op == endpoint
    exchange.respond({'code': -2019}, status=400)
    assert asyncio.run(api.request(op, AUTH, **payload)) == api.Reply(400, {'code': -2019})
    assert len(exchange.calls) == 1
    method, path, query = exchange.calls[0]
    assert (method, path) == (endpoint.method, endpoint.path)
    assert exchange.keys == [FAKES[0]]
    assert query.pop('timestamp')
    assert query.pop('signature')
    if endpoint != api.CANCEL_ALGO:
        assert query.pop('symbol') == SYMBOL
    assert query == params


def test_preserve_batch_decimals(exchange: Exchange) -> None:
    op, payload = build('batch', [ENTRY, SECOND | {'px': '1.000000000000000001'}])
    exchange.respond([ORDER, REJECT])
    assert asyncio.run(api.request(op, AUTH, **payload)).status == 200
    assert len(exchange.calls) == 1
    method, path, query = exchange.calls[0]
    assert (method, path) == ('POST', '/fapi/v1/batchOrders')
    orders = json.loads(query['batchOrders'])
    assert orders[1]['price'] == '1.000000000000000001'
    assert [r['newClientOrderId'] for r in orders] == ['open.123', 'open.234']
    assert all(
        r['positionSide'] == 'SHORT' and 'reduceOnly' not in r and 'closePosition' not in r
        for r in orders
    )


@pytest.mark.parametrize(
    'bad', [{'key': ['value', 'value']}, {'price': ['1.01']}, {'quantity': ['4']}, {}]
)
def test_wire_mismatch(bad: dict[str, list[str]]) -> None:
    with pytest.raises(ValueError, match=r'请求字段|序列化'):
        api.validate_wire({'price': '1'}, bad)


def test_no_additional_endpoint(exchange: Exchange) -> None:
    with pytest.raises(api.NotSentError):
        asyncio.run(api.request(api.Endpoint(api.TRADE, 'new_order', '/wrong', 'POST'), AUTH))
    with pytest.raises(api.NotSentError):
        asyncio.run(api.request(api.PLACE, AUTH, symbol=SYMBOL))
    assert not exchange.calls


@pytest.mark.parametrize(
    'data', [b'{"code":200,"code":400}', b'not json', TimeoutError('sensitive'), {'msg': FAKES[0]}]
)
def test_lost_reply_never_retried(data: object, exchange: Exchange) -> None:
    op, payload = build('open', [ENTRY])
    exchange.respond(data)
    with pytest.raises(ValueError, match='请求失败'):
        asyncio.run(api.request(op, AUTH, **payload))
    assert len(exchange.calls) == 1


@pytest.mark.parametrize(
    ('action', 'item', 'reply'),
    [
        ('open', ENTRY, ORDER),
        ('open', ENTRY, ORDER | {'status': 'FILLED', 'executedQty': '0.005'}),
        ('open', ENTRY, ORDER | {'status': 'PARTIALLY_FILLED', 'executedQty': '0.002'}),
        ('amend', AMEND, ORDER | {'origQty': '0.003', 'price': '98000'}),
        ('cancel', CANCEL, ORDER | {'status': 'CANCELED'}),
        ('protect', STOP, ALGO),
        (
            'cancel-algo',
            REMOVE,
            {'algoId': 456, 'clientAlgoId': 'c-456', 'code': '200', 'msg': 'success'},
        ),
    ],
)
def test_matching_receipts(action: str, item: Row, reply: Row) -> None:
    raw = reply | {'accountAlias': 'never expose', 'headers': {'anything': 'never expose'}}
    out, exit_code = receipt.report(action, [item], api.Reply(200, raw))
    assert exit_code == 0
    assert out['status'] == 'accepted'
    assert 'never expose' not in json.dumps(out)
    if action == 'open':
        assert out['ordId'] == '123'
        if reply['status'] == 'FILLED':
            assert 'cancelPreview' not in out
            return
        assert '--venue binance trade cancel-order --symbol BTCUSDT --order-ids 123' in str(
            out['cancelPreview']
        )
        assert '--submit' not in str(out['cancelPreview'])


@pytest.mark.parametrize(
    ('item', 'action', 'data'),
    [
        (ENTRY, 'open', ORDER | {'clientOrderId': 'other'}),
        (ENTRY, 'open', ORDER | {'symbol': 'ETHUSDT'}),
        (ENTRY, 'open', ORDER | {'side': 'BUY'}),
        (ENTRY, 'open', ORDER | {'positionSide': 'LONG'}),
        (ENTRY, 'open', ORDER | {'price': '95000.001'}),
        (ENTRY, 'open', ORDER | {'origQty': '0.0051'}),
        (ENTRY, 'open', ORDER | {'reduceOnly': True}),
        (ENTRY, 'open', ORDER | {'closePosition': True}),
        (ENTRY, 'open', ORDER | {'status': 'FILLED'}),
        (ENTRY, 'open', ORDER | {'status': 'EXPIRED'}),
        (ENTRY, 'open', ORDER | {'selfTradePreventionMode': 'NONE'}),
        (ENTRY, 'open', ORDER | REJECT),
        (ENTRY, 'open', [ORDER]),
        (ENTRY, 'open', UNCERTAIN),
        (ENTRY, 'open', REJECT | {'data': [ORDER]}),
        (ENTRY, 'open', {'code': -2010, 'msg': 'Duplicate order sent.'}),
        (CANCEL, 'cancel', ORDER),
        (AMEND, 'amend', ORDER),
        (
            REMOVE,
            'cancel-algo',
            {'algoId': 456, 'code': 200, 'msg': 'success', 'clientAlgoId': 'other'},
        ),
        (STOP, 'protect', ALGO | {'algoId': 0}),
        (STOP, 'protect', ALGO | {'workingType': 'CONTRACT_PRICE'}),
        (STOP, 'protect', ALGO | {'priceProtect': True}),
        (STOP, 'protect', ALGO | {'triggerPrice': '100001'}),
        (STOP, 'protect', ALGO | {'quantity': '0.003'}),
        (STOP, 'protect', ALGO | {'algoStatus': 'TRIGGERED'}),
    ],
)
def test_contradiction_is_unknown(item: Row, action: str, data: object) -> None:
    out, code = receipt.report(action, [item], api.Reply(200, data))
    assert out['status'] == 'unknown'
    assert code == 6
    assert '--venue binance' in str(out['lookup'])
    assert '--submit' not in str(out['lookup'])
    assert 'cancelPreview' not in out
    assert 'other' not in str(out)


@pytest.mark.parametrize(
    ('status', 'expected'), [(400, 'rejected'), (503, 'unknown'), (408, 'unknown')]
)
def test_top_level_rejection(status: int, expected: str) -> None:
    out, code = receipt.report('batch', [ENTRY, SECOND], api.Reply(status, REJECT))
    assert out['status'] == expected
    assert code == (4 if expected == 'rejected' else 6)
    assert out['rawResponse'] == REJECT


@pytest.mark.parametrize(
    ('data', 'states', 'top'),
    [
        ([ORDER, TWO], ['accepted', 'accepted'], 'accepted'),
        ([TWO, ORDER], ['accepted', 'accepted'], 'accepted'),
        ([ORDER, REJECT], ['accepted', 'rejected'], 'partial'),
        ([REJECT, TWO], ['rejected', 'accepted'], 'partial'),
        ([ORDER, UNCERTAIN], ['accepted', 'unknown'], 'unknown'),
        ([ORDER], ['accepted', 'unknown'], 'unknown'),
        ([REJECT], ['unknown', 'unknown'], 'unknown'),
        ([TWO, REJECT], ['unknown', 'accepted'], 'unknown'),
        ([ORDER, ORDER | {'symbol': 'ETHUSDT'}], ['unknown', 'unknown'], 'unknown'),
        ([ORDER, ORDER], ['unknown', 'unknown'], 'unknown'),
        ([ORDER, TWO | {'orderId': 123}], ['unknown', 'unknown'], 'unknown'),
        ([ORDER, TWO, REJECT], ['unknown', 'unknown'], 'unknown'),
        ([ORDER, None], ['unknown', 'unknown'], 'unknown'),
    ],
)
def test_batch_results(data: object, states: list[str], top: str) -> None:
    out, code = receipt.report('batch', [ENTRY, SECOND], api.Reply(200, data))
    assert out['status'] == top
    assert code == {'accepted': 0, 'partial': 5, 'unknown': 6}[top]
    rows = out['results']
    assert isinstance(rows, list)
    assert [r['status'] for r in rows] == states
    for row in rows:
        if row['status'] == 'unknown':
            assert row['lookup'].endswith('--client-id ' + row['clOrdId'])


def test_lost_batch_cancel() -> None:
    result, code = receipt.report('cancel', [CANCEL, CANCEL | {'ordId': '234'}], None)
    assert code == 6
    rows = result['results']
    assert isinstance(rows, list)
    assert rows[1]['lookup'].endswith('--order-id 234')
