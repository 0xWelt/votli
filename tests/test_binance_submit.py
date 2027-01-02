"""From CLI to REST request serialization, with the transport always intercepted."""

import asyncio
import json
import sys
import time
from typing import TYPE_CHECKING
from unittest.mock import Mock

import pytest

from votli import create_exchange
from votli.exchanges.binance import client as api
from votli.exchanges.binance import intent as binance_intent
from votli.exchanges.binance import preflight as binance_preflight

from tests.fixtures.binance import (
    ALGO,
    MARGIN,
    ORDER,
    POSITION,
    STAMP,
    SYMBOL,
    depth,
    product,
    quote,
)
from tests.fixtures.binance_orders import AMEND, BATCH, CANCEL, CONFIG, INFO, PROTECT, REMOVE, SHORT
from tests.helpers import CLIENT_ID, FAKES, run


if TYPE_CHECKING:
    from votli.core.values import Row
    from votli.products.derivatives.models import LimitPriceMatch

    from tests.fixtures.binance import Exchange

BIN = '--venue binance '
LIMIT = 'trade place-order --side sell --symbol ' + SHORT + '--order-type limit --price 95000'
CLOSE = 'trade place-order --side buy --symbol ' + SHORT + '--order-type market'
TAKE = 'trade place-algo-order --symbol ' + SHORT + '--tp 85000 --tp-type last'
ACK = ORDER | {'clientOrderId': CLIENT_ID}
FILL = ACK | {
    'type': 'MARKET',
    'origType': 'MARKET',
    'price': '0',
    'executedQty': '0.005',
    'status': 'FILLED',
    'side': 'BUY',
    'reduceOnly': True,
    'timeInForce': 'IOC',
}
STOP = ALGO | {'quantity': '0.005', 'clientAlgoId': CLIENT_ID}


@pytest.fixture(autouse=True)
def fixed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(binance_intent, 'uuid4', lambda: Mock(hex=CLIENT_ID))


def submit(
    exchange: Exchange,
    capsys: pytest.CaptureFixture[str],
    cmd: str,
    expected: int = 0,
    *,
    sent: bool = True,
) -> Row:
    assert run(BIN + cmd) == expected
    stream = capsys.readouterr()
    assert all(
        secret not in stream.out + stream.err for secret in (*FAKES, 'sensitive', 'signature=')
    )
    assert not exchange.responses
    mutations = [c for c in exchange.calls if c[0] != 'GET']
    if sent:
        assert mutations == [exchange.calls[-1]]
        assert exchange.keys[-1] == FAKES[0]
    else:
        assert not mutations
    final = json.loads(stream.out)
    assert final['exitCode'] == expected
    assert final['ok'] is (expected == 0)
    records = [*final['events'], final]
    if sent:
        assert records[0]['status'] == 'preview'
        assert records[0]['environment'] == 'live'
        assert records[0]['productChecked'] is True
        assert all(r['venue'] == 'binance' for r in records)
        assert [json.loads(line) for line in stream.err.splitlines()] == final['events']
    else:
        assert records[-1]['status'] == 'not_sent'
    return records[-1]


def test_limit(exchange: Exchange, capsys: pytest.CaptureFixture[str]) -> None:
    exchange.respond(INFO, CONFIG, MARGIN, INFO, ACK)
    res = submit(exchange, capsys, LIMIT)
    assert res['status'] == 'accepted'
    assert res['ordId'] == '123'
    assert res['clOrdId'] == CLIENT_ID
    assert exchange.keys == [None, FAKES[0], FAKES[0], None, FAKES[0]]
    assert [c[1] for c in exchange.calls] == [
        '/fapi/v1/exchangeInfo',
        '/fapi/v1/accountConfig',
        '/fapi/v1/symbolConfig',
        '/fapi/v1/exchangeInfo',
        '/fapi/v1/order',
    ]
    assert exchange.calls[-1][2]['positionSide'] == 'SHORT'
    assert '--venue binance' in str(res['cancelPreview'])
    assert run(str(res['cancelPreview']).removeprefix('vt '), '') == 0
    preview = json.loads(capsys.readouterr().out)
    assert preview['action'] == 'cancel_order'
    assert preview['environment'] == 'offline'
    assert preview['order']['ordId'] == '123'
    assert len(exchange.calls) == 5


def test_market_isolated(exchange: Exchange, capsys: pytest.CaptureFixture[str]) -> None:
    mark = quote(markPrice='91000')
    margin = [{'symbol': SYMBOL, 'marginType': 'ISOLATED'}]
    exchange.respond(
        INFO, mark, CONFIG, margin, INFO, mark, FILL | {'positionSide': 'LONG', 'reduceOnly': False}
    )
    res = submit(
        exchange,
        capsys,
        LIMIT.replace('cross', 'isolated')
        .replace('short', 'long')
        .replace('sell', 'buy')
        .replace('--order-type limit --price 95000', '--order-type market'),
    )
    assert res['state'] == 'filled'
    assert 'cancelPreview' not in res
    assert exchange.calls[-1][2]['positionSide'] == 'LONG'


def test_partial_batch(exchange: Exchange, capsys: pytest.CaptureFixture[str]) -> None:
    first = CLIENT_ID[:30] + '01'
    exchange.respond(
        INFO,
        CONFIG,
        MARGIN,
        INFO,
        [ACK | {'clientOrderId': first}, {'code': -2019, 'msg': 'Margin is insufficient.'}],
    )
    result = submit(exchange, capsys, BATCH, 5)
    assert result['status'] == 'partial'
    assert result['error'] == {'code': 'partial', 'message': '仅部分委托受理，请逐笔核对。'}
    assert str(result['cancelPreview']).endswith(
        'trade cancel-order --symbol BTCUSDT --order-ids 123'
    )
    encoded = json.loads(exchange.calls[-1][2]['batchOrders'])
    assert [r['newClientOrderId'] for r in encoded] == [first, CLIENT_ID[:30] + '02']


def test_close_after_reservations(exchange: Exchange, capsys: pytest.CaptureFixture[str]) -> None:
    partial = ORDER | {'status': 'PARTIALLY_FILLED', 'side': 'BUY', 'executedQty': '0.004'}
    remainder = ALGO | {'quantity': '0.001'}
    exchange.respond(
        INFO, CONFIG, MARGIN, [POSITION], [partial], [remainder], [POSITION], INFO, FILL
    )
    res = submit(exchange, capsys, CLOSE)
    assert res['status'] == 'accepted'
    assert res['state'] == 'filled'
    params = exchange.calls[-1][2]
    assert params['side'] == 'BUY'
    assert params['positionSide'] == 'SHORT'
    assert not {'reduceOnly', 'closePosition', 'price'} & params.keys()


@pytest.mark.parametrize('cmd', [PROTECT, TAKE])
def test_protect(cmd: str, exchange: Exchange, capsys: pytest.CaptureFixture[str]) -> None:
    price = quote(markPrice='92000') if cmd == PROTECT else quote(price='92000')
    response = (
        STOP
        if cmd == PROTECT
        else STOP
        | {
            'orderType': 'TAKE_PROFIT_MARKET',
            'workingType': 'CONTRACT_PRICE',
            'triggerPrice': '85000',
        }
    )
    exchange.respond(
        INFO, price, CONFIG, MARGIN, [POSITION], [ORDER], [], [POSITION], INFO, price, response
    )
    res = submit(exchange, capsys, cmd)
    assert res['status'] == 'accepted'
    assert res['algoId'] == '456'
    method, path, params = exchange.calls[-1]
    assert (method, path) == ('POST', '/fapi/v1/algoOrder')
    assert params['workingType'] == response['workingType']
    assert params['type'] == response['orderType']
    assert not {'price', 'closePosition', 'reduceOnly'} & params.keys()


@pytest.mark.parametrize(
    ('options', 'qty', 'price'),
    [
        ('--price 95300', '0.005', '95300'),
        ('--unit base --quantity 0.004', '0.004', '95000'),
        ('--price 95300 --unit base --quantity 0.003', '0.003', '95300'),
    ],
)
def test_amend(
    options: str, qty: str, price: str, exchange: Exchange, capsys: pytest.CaptureFixture[str]
) -> None:
    exchange.respond(INFO, CONFIG, ORDER, ORDER, INFO, ORDER | {'origQty': qty, 'price': price})
    result = submit(
        exchange, capsys, 'trade amend-order --symbol BTCUSDT --order-id 123 ' + options
    )
    assert result['status'] == 'accepted'
    assert result['ordId'] == '123'
    method, path, params = exchange.calls[-1]
    assert (method, path) == ('PUT', '/fapi/v1/order')
    assert params['quantity'] == qty
    assert params['price'] == price
    assert 'reduceOnly' not in params


@pytest.mark.parametrize('count', [1, 2])
def test_cancel(count: int, exchange: Exchange, capsys: pytest.CaptureFixture[str]) -> None:
    pending = [ORDER, ORDER | {'orderId': 124, 'clientOrderId': 'open.124'}][:count]
    result = [item | {'status': 'CANCELED'} for item in reversed(pending)]
    exchange.respond(INFO, CONFIG, pending, pending, INFO, result[0] if count == 1 else result)
    out = submit(exchange, capsys, CANCEL + (' 124' if count == 2 else ''))
    assert out['status'] == 'accepted'
    assert exchange.calls[-1][0] == 'DELETE'


def test_cancel_algo(exchange: Exchange, capsys: pytest.CaptureFixture[str]) -> None:
    exchange.respond(
        INFO,
        CONFIG,
        ALGO,
        [ALGO],
        ALGO,
        [ALGO],
        INFO,
        {'algoId': 456, 'clientAlgoId': 'c-456', 'code': '200', 'msg': 'success'},
    )
    result = submit(exchange, capsys, REMOVE)
    assert result['status'] == 'accepted'
    assert exchange.calls[-1][:2] == ('DELETE', '/fapi/v1/algoOrder')


@pytest.mark.parametrize(
    ('cmd', 'replies', 'expected'),
    [
        (LIMIT, [INFO, CONFIG | {'dualSidePosition': False}], 3),
        (LIMIT, [INFO, CONFIG | {'canTrade': False}], 1),
        (LIMIT, [INFO, CONFIG | {'canTrade': 'true'}], 1),
        (LIMIT, [INFO, CONFIG, [{'symbol': SYMBOL, 'marginType': 'ISOLATED'}]], 1),
        (LIMIT.replace('cross', 'isolated'), [INFO, CONFIG | {'multiAssetsMargin': True}], 3),
        (LIMIT, [INFO, CONFIG, MARGIN, {'symbols': [product(deliveryDate=4133404800001)]}], 1),
        (CLOSE, [INFO, CONFIG, MARGIN, []], 1),
        (CLOSE, [INFO, CONFIG, MARGIN, [POSITION | {'positionSide': 'BOTH'}]], 1),
        (
            CLOSE,
            [
                INFO,
                CONFIG,
                MARGIN,
                [POSITION],
                [],
                [ALGO | {'quantity': '0', 'closePosition': True}],
            ],
            1,
        ),
        (CLOSE, [INFO, CONFIG, MARGIN, [POSITION], [ORDER | {'side': 'BUY'}], [], [POSITION]], 1),
        (
            CLOSE,
            [INFO, CONFIG, MARGIN, [POSITION], [], [ALGO | {'quantity': '0.003'}], [POSITION]],
            1,
        ),
        (
            CLOSE,
            [INFO, CONFIG, MARGIN, [POSITION], [], [], [POSITION | {'positionAmt': '-0.006'}]],
            1,
        ),
        (CLOSE, [INFO, CONFIG, MARGIN, [POSITION], [], [ALGO | {'positionSide': 'BOTH'}]], 1),
        (AMEND, [INFO, CONFIG, ORDER, ORDER | {'updateTime': STAMP + 1}], 1),
        (AMEND, [INFO, CONFIG, ORDER | {'type': 'MARKET'}], 3),
        (AMEND, [INFO, CONFIG, ORDER | {'origType': 'STOP'}], 3),
        (AMEND, [INFO, CONFIG, ORDER | {'timeInForce': 'GTX'}], 3),
        (AMEND, [INFO, CONFIG, ORDER | {'side': 'BUY'}], 3),
        (AMEND, [INFO, CONFIG, ORDER | {'reduceOnly': True}], 3),
        (AMEND, [INFO, CONFIG, ORDER | {'priceMatch': 'QUEUE'}], 3),
        (AMEND.replace('95300', '95000'), [INFO, CONFIG, ORDER], 1),
        (
            AMEND + ' --unit base --quantity 0.001',
            [INFO, CONFIG, ORDER | {'executedQty': '0.001', 'status': 'PARTIALLY_FILLED'}],
            1,
        ),
        (CANCEL, [INFO, CONFIG, []], 1),
        (CANCEL, [INFO, CONFIG, [ORDER], []], 1),
        (CANCEL, [INFO, CONFIG, [ORDER], [ORDER | {'clientOrderId': 'different'}]], 1),
        (REMOVE, [INFO, CONFIG, ALGO | {'side': 'SELL'}], 3),
        (REMOVE, [INFO, CONFIG, ALGO, [ALGO | {'quantity': '0.001'}]], 1),
        (REMOVE, [INFO, CONFIG, ALGO, [ALGO], ALGO | {'algoStatus': 'TRIGGERED'}], 3),
    ],
)
def test_preflight_stops_before_write(
    cmd: str,
    replies: list[object],
    expected: int,
    exchange: Exchange,
    capsys: pytest.CaptureFixture[str],
) -> None:
    exchange.respond(*replies)
    submit(exchange, capsys, cmd, expected, sent=False)


def test_trigger_crossing_between_checks(
    exchange: Exchange, capsys: pytest.CaptureFixture[str]
) -> None:
    exchange.respond(
        INFO,
        quote(markPrice='95000'),
        CONFIG,
        MARGIN,
        [POSITION],
        [],
        [],
        [POSITION],
        INFO,
        quote(markPrice='100000'),
    )
    submit(exchange, capsys, PROTECT, 1, sent=False)


def test_elapsed_limit(
    exchange: Exchange, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    exchange.respond(INFO, CONFIG, MARGIN, INFO)
    monkeypatch.setattr(binance_preflight, 'time', Mock(monotonic=Mock(side_effect=[0, 10.001])))
    submit(exchange, capsys, LIMIT, 1, sent=False)


def test_unattended_submit_requires_profile(
    exchange: Exchange,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    wire: Mock,
) -> None:
    monkeypatch.setattr(sys.stdin, 'isatty', lambda: False)
    submit(exchange, capsys, LIMIT, 1, sent=False)
    wire.credentials.assert_not_called()


def test_no_network_after_encoding_drift(
    exchange: Exchange, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    exchange.respond(INFO, CONFIG, MARGIN, INFO)
    monkeypatch.setattr(api, 'validate_wire', Mock(side_effect=ValueError('sensitive')))
    submit(exchange, capsys, LIMIT, 1, sent=False)


@pytest.mark.parametrize(
    'response',
    [
        TimeoutError('sensitive'),
        KeyboardInterrupt(),
        b'{"status":',
        b'{"status":"NEW","status":"REJECTED"}',
        {'code': -1007, 'msg': 'Unknown error'},
        ACK | {'orderId': 0},
        ACK | {'apiKey': FAKES[0]},
    ],
)
def test_lookup_after_unknown(
    response: object, exchange: Exchange, wire: Mock, capsys: pytest.CaptureFixture[str]
) -> None:
    wire.credentials.side_effect = FAKES[:2] * 2
    exchange.respond(INFO, CONFIG, MARGIN, INFO, response)
    result = submit(exchange, capsys, LIMIT, 6)
    assert result['status'] == 'unknown'
    assert (
        result['lookup']
        == f'vt --venue binance trade get-order --symbol BTCUSDT --client-id {CLIENT_ID}'
    )
    exchange.respond(ACK)
    assert run(str(result['lookup']).removeprefix('vt '), '') == 0
    assert json.loads(capsys.readouterr().out)['action'] == 'get_order'
    assert exchange.calls[-1][0] == 'GET'
    assert sum(c[0] != 'GET' for c in exchange.calls) == 1


def test_unknown_protection(
    exchange: Exchange, wire: Mock, capsys: pytest.CaptureFixture[str]
) -> None:
    price = quote(markPrice='91000')
    wire.credentials.side_effect = FAKES[:2] * 2
    exchange.respond(
        INFO, price, CONFIG, MARGIN, [POSITION], [], [], [POSITION], INFO, price, TimeoutError()
    )
    result = submit(exchange, capsys, PROTECT, 6)
    assert str(result['lookup']).endswith(
        f'trade get-algo-order --symbol BTCUSDT --algo-client-id {CLIENT_ID}'
    )
    exchange.respond(STOP)
    assert run(str(result['lookup']).removeprefix('vt '), '') == 0
    assert json.loads(capsys.readouterr().out)['action'] == 'get_algo_order'
    assert exchange.calls[-1][0] == 'GET'
    assert sum(c[0] != 'GET' for c in exchange.calls) == 1


def test_rejected(exchange: Exchange, capsys: pytest.CaptureFixture[str]) -> None:
    exchange.respond(INFO, CONFIG, MARGIN, INFO)
    exchange.respond({'code': -2019, 'msg': 'Margin is insufficient.'}, status=400)
    result = submit(exchange, capsys, LIMIT, 4)
    assert result['status'] == 'rejected'
    assert result['code'] == '-2019'


def test_fill_total_does_not_go_back(
    exchange: Exchange, capsys: pytest.CaptureFixture[str]
) -> None:
    partial = ORDER | {'status': 'PARTIALLY_FILLED', 'executedQty': '0.002'}
    exchange.respond(INFO, CONFIG, partial, partial, INFO, ORDER | {'price': '95300'})
    out = submit(exchange, capsys, AMEND, 6)
    assert out['status'] == 'unknown'
    assert str(out['lookup']).endswith('--order-id 123')


@pytest.mark.parametrize(
    ('symbol', 'category', 'kind'),
    [
        ('OPENAIUSDT', 'TRADIFI_PERPETUAL', 'PREMARKET'),
        ('示例USDT', 'PERPETUAL', 'COIN'),
        ('EXAMPLEUSDT', 'PERPETUAL', 'INDEX'),
        ('EXAMPLEUSDT', 'TRADIFI_PERPETUAL', 'EQUITY'),
        ('EXAMPLEUSDT', 'TRADIFI_PERPETUAL', 'HK_EQUITY'),
        ('EXAMPLEUSDT', 'TRADIFI_PERPETUAL', 'FX'),
        ('EXAMPLEUSDT', 'TRADIFI_PERPETUAL', 'COMMODITY'),
    ],
)
def test_native_symbol_verified(
    symbol: str, category: str, kind: str, exchange: Exchange, capsys: pytest.CaptureFixture[str]
) -> None:
    info = {'symbols': [product(symbol, contractType=category, underlyingType=kind)]}
    exchange.respond(info, CONFIG, [MARGIN[0] | {'symbol': symbol}], info, ACK | {'symbol': symbol})
    result = submit(exchange, capsys, LIMIT.replace(SYMBOL, symbol))
    assert result['sizeUnit'] == symbol[:-4]
    assert exchange.calls[-1][2]['symbol'] == symbol


@pytest.mark.parametrize(
    ('contract', 'kind'),
    [
        ('PERPETUAL', 'EQUITY'),
        ('TRADIFI_PERPETUAL', 'UNKNOWN'),
        ('PERPETUAL', 'UNKNOWN'),
        ('CURRENT_QUARTER', 'COIN'),
    ],
)
def test_other_markets_rejected(
    contract: str, kind: str, exchange: Exchange, capsys: pytest.CaptureFixture[str], wire: Mock
) -> None:
    info = {'symbols': [product('EXAMPLEUSDT', contractType=contract, underlyingType=kind)]}
    exchange.respond(info)
    r = submit(exchange, capsys, LIMIT.replace(SYMBOL, 'EXAMPLEUSDT'), 3, sent=False)
    assert not r['supported']
    wire.credentials.assert_not_called()


@pytest.mark.parametrize('opening', [True, False])
def test_one_way(exchange: Exchange, capsys: pytest.CaptureFixture[str], *, opening: bool) -> None:
    exchange.respond(
        INFO, CONFIG | {'dualSidePosition': False}, MARGIN, [POSITION | {'positionSide': 'BOTH'}]
    )
    if not opening:
        exchange.respond([], [], [POSITION | {'positionSide': 'BOTH'}])
    exchange.respond(INFO, (ACK if opening else FILL) | {'positionSide': 'BOTH'})
    res = submit(exchange, capsys, (LIMIT if opening else CLOSE) + ' --position-mode one-way')
    assert res['positionMode'] == 'one-way'
    assert exchange.calls[-1][2]['positionSide'] == 'BOTH'
    assert exchange.calls[-1][2].get('reduceOnly') == (None if opening else 'true')


def test_net_entry_does_not_offset(exchange: Exchange, capsys: pytest.CaptureFixture[str]) -> None:
    exchange.respond(
        INFO,
        CONFIG | {'dualSidePosition': False},
        MARGIN,
        [POSITION | {'positionSide': 'BOTH', 'positionAmt': '0.007'}],
    )
    submit(exchange, capsys, LIMIT + ' --position-mode one-way', 1, sent=False)


@pytest.mark.parametrize('acknowledged', [True, False])
def test_net_stop(
    exchange: Exchange, capsys: pytest.CaptureFixture[str], *, acknowledged: bool
) -> None:
    price = quote(markPrice='92000')
    pos = POSITION | {'positionSide': 'BOTH'}
    ack = STOP | {'positionSide': 'BOTH', 'reduceOnly': acknowledged}
    exchange.respond(
        INFO,
        price,
        CONFIG | {'dualSidePosition': False},
        MARGIN,
        [pos],
        [],
        [],
        [pos],
        INFO,
        price,
        ack,
    )
    submit(exchange, capsys, PROTECT + ' --position-mode one-way', 0 if acknowledged else 6)
    assert exchange.calls[-1][2]['reduceOnly'] == 'true'
    assert exchange.calls[-1][2]['positionSide'] == 'BOTH'


@pytest.mark.parametrize('policy', ['GTX', 'GTC'])
def test_maker_policy(exchange: Exchange, capsys: pytest.CaptureFixture[str], policy: str) -> None:
    info = {'symbols': [product(timeInForce=['GTX'])]}
    exchange.respond(
        info, CONFIG, MARGIN, info, ACK | {'timeInForce': policy, 'selfTradePreventionMode': 'NONE'}
    )
    submit(exchange, capsys, LIMIT + ' --post-only', 0 if policy == 'GTX' else 6)
    assert exchange.calls[-1][2]['timeInForce'] == 'GTX'
    assert 'selfTradePreventionMode' not in exchange.calls[-1][2]


def test_no_gtx(exchange: Exchange, capsys: pytest.CaptureFixture[str]) -> None:
    exchange.respond(INFO)
    submit(exchange, capsys, LIMIT + ' --post-only', 3, sent=False)


@pytest.mark.parametrize(
    ('policy', 'state', 'qty', 'code'),
    [
        ('IOC', 'EXPIRED', '0.001', 0),
        ('FOK', 'EXPIRED', '0', 0),
        ('FOK', 'EXPIRED', '0.001', 6),
        ('FOK', 'FILLED', '0.005', 0),
        ('FOK', 'NEW', '0', 0),
        ('IOC', 'EXPIRED', '0.005', 6),
    ],
)
def test_immediate_policy(
    exchange: Exchange,
    capsys: pytest.CaptureFixture[str],
    policy: str,
    state: str,
    qty: str,
    code: int,
) -> None:
    exchange.respond(
        INFO,
        CONFIG,
        MARGIN,
        INFO,
        ACK | {'timeInForce': policy, 'status': state, 'executedQty': qty},
    )
    data = submit(exchange, capsys, LIMIT + ' --time-in-force ' + policy.lower(), code)
    assert exchange.calls[-1][2]['timeInForce'] == policy
    assert ('selfTradePreventionMode' in exchange.calls[-1][2]) == (policy == 'IOC')
    assert 'cancelPreview' not in data
    if not code:
        assert data['accFillSz'] == qty
        assert data['state'] == ('live' if state == 'NEW' else state.lower())


@pytest.mark.parametrize('ack', [True, False])
def test_reduce_only_requested(
    exchange: Exchange, capsys: pytest.CaptureFixture[str], *, ack: bool
) -> None:
    pos = POSITION | {'positionSide': 'BOTH'}
    exchange.respond(
        INFO,
        CONFIG | {'dualSidePosition': False},
        MARGIN,
        [pos],
        [],
        [],
        [pos],
        INFO,
        FILL | {'positionSide': 'BOTH', 'reduceOnly': ack},
    )
    response = submit(
        exchange, capsys, CLOSE + ' --position-mode one-way --reduce-only', 0 if ack else 6
    )
    assert response['reduceOnlyVia'] == 'flag'
    assert exchange.calls[-1][2]['reduceOnly'] == 'true'


@pytest.mark.parametrize('px', ['100100', '100200'])
def test_native_stop_limit(
    exchange: Exchange, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], px: str
) -> None:
    monkeypatch.setattr('votli.products.derivatives.trigger.uuid4', lambda: Mock(hex=CLIENT_ID))
    info = {'symbols': [product(orderTypes=['LIMIT', 'STOP'])]}
    mark = quote(markPrice='90000')
    exchange.respond(
        info,
        mark,
        CONFIG,
        MARGIN,
        [POSITION],
        [],
        [],
        [POSITION],
        info,
        mark,
        STOP | {'price': px, 'orderType': 'STOP', 'timeInForce': 'GTC'},
    )
    result = submit(exchange, capsys, PROTECT + ' --sl-limit 100100', 0 if px == '100100' else 6)
    assert result['protectionScope'] == 'position'
    assert result['protectionVerified'] is False
    assert exchange.calls[-1][2]['type'] == 'STOP'
    assert exchange.calls[-1][2]['price'] == '100100'


def test_caller_order_id(
    exchange: Exchange, wire: Mock, capsys: pytest.CaptureFixture[str]
) -> None:
    wire.credentials.side_effect = FAKES[:2] * 2
    ref = 'X_1.i:2/3'
    exchange.respond(INFO, CONFIG, MARGIN, INFO, TimeoutError())
    result = submit(exchange, capsys, LIMIT + ' --client-id ' + ref, 6)
    assert exchange.calls[-1][2]['newClientOrderId'] == ref
    assert (
        result['lookup'] == f'vt --venue binance trade get-order --symbol BTCUSDT --client-id {ref}'
    )
    exchange.respond(ACK | {'clientOrderId': ref})
    assert run(str(result['lookup']).removeprefix('vt '), '') == 0
    assert exchange.calls[-1][2]['origClientOrderId'] == ref


GTD_INFO = {'symbols': [product(timeInForce=['GTC', 'GTD'])]}


@pytest.mark.parametrize('shift', [0, 1000, None])
def test_gtd_limit(
    exchange: Exchange, capsys: pytest.CaptureFixture[str], shift: int | None
) -> None:
    end = (int(time.time()) + 1200) * 1000
    ack = ACK | {'timeInForce': 'GTD', 'goodTillDate': end + shift if shift is not None else None}
    exchange.respond(GTD_INFO, CONFIG, MARGIN, GTD_INFO, ack)
    submit(
        exchange,
        capsys,
        LIMIT + f' --time-in-force gtd --good-till-date {end}',
        0 if shift == 0 else 6,
    )
    params = exchange.calls[-1][2]
    assert params['goodTillDate'] == str(end)
    assert params['timeInForce'] == 'GTD'


def test_gtd_deadline(exchange: Exchange, monkeypatch: pytest.MonkeyPatch) -> None:
    prefix = BIN + LIMIT + ' --time-in-force gtd'
    now = int(time.time())
    for args in (prefix, BIN + LIMIT + f' --good-till-date {(now + 900) * 1000}'):
        with pytest.raises(SystemExit) as caught:
            run(args, '')
        assert caught.value.code == 2
    for value in ((now + 600) * 1000, (now + 900) * 1000 + 1, 253402300799000):
        assert run(prefix + f' --good-till-date {value}', '') == 1
    assert not exchange.calls
    end = (now + 700) * 1000
    cmd = prefix + f' --good-till-date {end}'
    exchange.respond(INFO)
    assert run(cmd, '--check') == 3
    monkeypatch.setattr(api.time, 'time_ns', lambda: (now + 100) * 10**9)
    with pytest.raises(api.NotSentError):
        api.require_fields(
            api.PLACE,
            {
                'symbol': SYMBOL,
                'type': 'LIMIT',
                'side': 'SELL',
                'quantity': '0.005',
                'price': '95000',
                'time_in_force': 'GTD',
                'good_till_date': end,
                'position_side': 'SHORT',
                'new_client_order_id': 'abc',
            },
        )


def test_python_gtd(exchange: Exchange) -> None:
    async def invoke() -> None:
        async with create_exchange('binance') as ex:
            end = (int(time.time()) + 1200) * 1000
            result = await ex.trade.place_order(
                symbol=SYMBOL,
                side='sell',
                position_side='short',
                margin_mode='cross',
                unit='base',
                order_type='limit',
                price='95000',
                quantity='0.005',
                time_in_force='gtd',
                good_till_date=end,
                check=True,
            )
            order = result.final['order']
            assert isinstance(order, dict)
            assert order['goodTillDate'] == end

    exchange.respond(GTD_INFO)
    asyncio.run(invoke())
    assert len(exchange.calls) == 1


MATCH = LIMIT.replace('--price 95000', '--price-match opponent_5')


@pytest.mark.parametrize('reply', ['OPPONENT_5', 'NONE', 'QUEUE_5'])
def test_native_book_limit(
    exchange: Exchange, capsys: pytest.CaptureFixture[str], reply: str
) -> None:
    exchange.respond(
        INFO,
        depth(),
        CONFIG,
        MARGIN,
        INFO,
        depth(mid=95001),
        ACK | {'priceMatch': reply, 'price': '94996'},
    )
    submit(exchange, capsys, MATCH, 0 if reply == 'OPPONENT_5' else 6)
    assert exchange.calls[1][1] == '/fapi/v1/depth'
    assert exchange.calls[1][2] == {'symbol': SYMBOL, 'limit': '5'}
    params = exchange.calls[-1][2]
    assert params['type'] == 'LIMIT'
    assert params['priceMatch'] == 'OPPONENT_5'
    assert 'price' not in params


@pytest.mark.parametrize(
    ('mode', 'buy', 'level', 'price'),
    [
        ('queue', False, 1, '95001'),
        ('queue_10', True, 10, '94990'),
        ('opponent_20', True, 20, '95020'),
        ('opponent', False, 1, '94999'),
    ],
)
def test_book_reference(
    exchange: Exchange, mode: LimitPriceMatch, buy: bool, level: int, price: str
) -> None:
    async def invoke() -> None:
        async with create_exchange('binance') as ex:
            result = await ex.trade.place_order(
                symbol=SYMBOL,
                side='buy' if buy else 'sell',
                position_side='long' if buy else 'short',
                margin_mode='cross',
                unit='base',
                order_type='limit',
                price_match=mode,
                quantity='0.005',
                check=True,
            )
            order, terms = result.final['order'], result.final['terms']
            assert isinstance(order, dict)
            assert isinstance(terms, dict)
            assert 'px' not in order
            assert order['priceMatch'] == mode.upper()
            assert terms['priceMatchReference'] == price

    exchange.respond(INFO, depth(max(5, level)))
    asyncio.run(invoke())
    assert exchange.calls[-1][2]['limit'] == str(max(5, level))


@pytest.mark.parametrize(
    'book',
    [depth(4), depth(mid=9000), depth() | {'E': STAMP}, depth() | {'asks': [['94999', '2']]}],
)
def test_book_guard(exchange: Exchange, capsys: pytest.CaptureFixture[str], book: Row) -> None:
    exchange.respond(INFO, depth(), CONFIG, MARGIN, INFO, book)
    submit(exchange, capsys, MATCH, 1, sent=False)


def test_match_limits_only(exchange: Exchange) -> None:
    for cmd in (LIMIT + ' --price-match queue', CLOSE + ' --price-match queue'):
        with pytest.raises(SystemExit) as caught:
            run(BIN + cmd, '')
        assert caught.value.code == 2
    assert (
        run(
            '--product coin_perpetual '
            + BIN
            + MATCH.replace(SYMBOL, 'BTCUSD_PERP').replace('unit base', 'unit contract'),
            '',
        )
        == 3
    )
    assert not exchange.calls


def test_depth_respects_percent_price(
    exchange: Exchange, capsys: pytest.CaptureFixture[str]
) -> None:
    contract = product()
    filters = contract['filters']
    assert isinstance(filters, list)
    filters.append(
        {'filterType': 'PERCENT_PRICE', 'multiplierDown': '0.95', 'multiplierUp': '1.05'}
    )
    exchange.respond({'symbols': [contract]}, depth(), quote(markPrice='100000'))
    submit(exchange, capsys, MATCH, 1, sent=False)


@pytest.mark.parametrize(
    ('stp', 'state', 'filled'),
    [
        ('expire_both', 'EXPIRED_IN_MATCH', '0.002'),
        ('expire_maker', 'NEW', '0'),
        ('expire_taker', 'EXPIRED_IN_MATCH', '0'),
    ],
)
def test_stp(
    exchange: Exchange, capsys: pytest.CaptureFixture[str], stp: str, state: str, filled: str
) -> None:
    exchange.respond(
        INFO,
        CONFIG,
        MARGIN,
        INFO,
        ACK | {'selfTradePreventionMode': stp.upper(), 'status': state, 'executedQty': filled},
    )
    result = submit(exchange, capsys, LIMIT + ' --self-trade-prevention ' + stp)
    assert exchange.calls[-1][2]['selfTradePreventionMode'] == stp.upper()
    assert ('cancelPreview' in result) == (state == 'NEW')
    if state != 'NEW':
        assert result['state'] == 'expired_in_match'
        assert result['accFillSz'] == filled


def test_batch_stp(exchange: Exchange, capsys: pytest.CaptureFixture[str]) -> None:
    one = ACK | {
        'clientOrderId': CLIENT_ID[:30] + '01',
        'selfTradePreventionMode': 'EXPIRE_MAKER',
        'timeInForce': 'IOC',
        'status': 'EXPIRED',
    }
    exchange.respond(INFO, CONFIG, MARGIN, INFO, [one, {'code': -2019}])
    submit(exchange, capsys, BATCH + ' --time-in-force ioc --self-trade-prevention expire_maker', 5)
    encoded = json.loads(exchange.calls[-1][2]['batchOrders'])
    assert [i['selfTradePreventionMode'] for i in encoded] == ['EXPIRE_MAKER'] * 2


@pytest.mark.parametrize(
    'cmd',
    [LIMIT + ' --post-only', LIMIT + ' --time-in-force fok', CLOSE, BATCH + ' --time-in-force fok'],
)
def test_inactive_stp(exchange: Exchange, cmd: str) -> None:
    assert run(BIN + cmd + ' --self-trade-prevention expire_taker') == 3
    assert not exchange.calls


def test_python_stp(exchange: Exchange) -> None:
    async def invoke() -> None:
        async with create_exchange('binance', product='usdc_perpetual') as ex:
            result = await ex.trade.place_order(
                symbol='BTCUSDC',
                side='sell',
                position_side='short',
                margin_mode='cross',
                unit='base',
                quantity='1',
                order_type='limit',
                price='95000',
                self_trade_prevention='expire_both',
            )
            order = result.final['order']
            assert isinstance(order, dict)
            assert order['selfTradePreventionMode'] == 'EXPIRE_BOTH'
            assert '同交易组' in str(result.final['warning'])
        async with create_exchange('binance', product='coin_perpetual') as inverse:
            assert not inverse.capabilities.order_stp_modes
            assert not inverse.capabilities.batch_stp_modes

    asyncio.run(invoke())
    assert not exchange.calls
