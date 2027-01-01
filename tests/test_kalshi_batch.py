"""Test per-tier and per-order V2 behavior without a private connection."""

import asyncio
import base64
import json
from typing import TYPE_CHECKING

import pytest
from cryptography.hazmat.primitives.asymmetric import ed25519

from votli import create_exchange
from votli.core import transport

from tests.fixtures.kalshi import LIVE, OID, ONE, PREFIX, SCOPE, SYMBOL, connect, login
from tests.helpers import run


if TYPE_CHECKING:
    from tests.rest_helpers import Wire

PATH = '/trade-api/v2/portfolio/events/orders/batched'
COST = {'default_cost': 10, 'endpoint_costs': [{'path': PATH, 'method': 'DELETE', 'cost': 2}]}
LIMITS = {'write': {'refill_rate': 100, 'bucket_capacity': 100}}
OTHER = 'bdd3efb6-f83a-4d03-b628-c731cb8f636d'
CANCEL = PREFIX + 'trade cancel-order' + SCOPE + f' --order-ids {OID} {OTHER}'
FIRST = {'order': LIVE}
SECOND = {'order': LIVE | {'order_id': OTHER, 'client_order_id': 'other'}}
A = {'order_id': OID, 'client_order_id': 'test', 'ts_ms': 1777777777700, 'reduced_by': '2.50'}
B = A | {'order_id': OTHER, 'client_order_id': 'other'}
ERROR = {
    'order_id': OTHER,
    'error': {'code': 'not_found', 'message': 'private'},
    'reduced_by': '0.00',
}


@pytest.fixture
def api(monkeypatch: pytest.MonkeyPatch) -> Wire:
    login()
    return connect(monkeypatch)


@pytest.mark.parametrize(
    ('body', 'code'),
    [
        ({'orders': [A, B]}, 0),
        ({'orders': [A, B | {'reduced_by': '1.99'}]}, 5),
        ({'orders': [A, ERROR]}, 5),
        ({'orders': [A, ERROR | {'error': {'code': 'exchange_unavailable'}}]}, 6),
        ({'orders': [A, ERROR | {'error': {'code': 'request_timeout'}}]}, 6),
        ({'orders': [A, ERROR | {'reduced_by': '1'}]}, 6),
        ({'orders': [A, B | {'client_order_id': 'test'}]}, 6),
        ({'orders': [A, B | {'reduced_by': '2.51'}]}, 6),
        ({'orders': [A, None]}, 6),
        ({'orders': [B, A]}, 6),
        ({'orders': [A]}, 6),
        (transport.Response(400, b'{"error":{"code":"too_many_orders_in_batch"}}'), 4),
        (TimeoutError(), 6),
    ],
)
def test_cancel(api: Wire, capsys: pytest.CaptureFixture[str], body: object, code: int) -> None:
    key = login()
    assert isinstance(key, ed25519.Ed25519PublicKey)
    assert run(CANCEL, '') == 0
    plan = json.loads(capsys.readouterr().out)
    assert not api.calls
    api.reply(ONE, COST, LIMITS, FIRST, SECOND, body)
    assert run(CANCEL) == code
    result = json.loads(capsys.readouterr().out)
    assert 'private' not in str(result)
    assert result['lookups'] == plan['lookups']
    assert [v[0] for v in api.calls] == ['GET'] * 5 + ['DELETE']
    assert 'KALSHI-ACCESS-SIGNATURE' not in api.calls[1][2]
    assert api.calls[1][1].endswith('/account/endpoint_costs')
    assert api.calls[2][1].endswith('/account/limits')
    assert 'KALSHI-ACCESS-SIGNATURE' in api.calls[2][2]
    _, url, headers, _ = api.calls[-1]
    assert url == 'https://external-api.kalshi.com' + PATH
    assert api.body() == {
        'orders': [
            {'market_ticker': SYMBOL, 'subaccount': 2, 'order_id': k, 'exchange_index': 2}
            for k in (OID, OTHER)
        ]
    }
    key.verify(
        base64.b64decode(headers['KALSHI-ACCESS-SIGNATURE']),
        (headers['KALSHI-ACCESS-TIMESTAMP'] + 'DELETE' + PATH).encode(),
    )
    if code == 5:
        assert result['results'][0]['status'] == 'accepted'
        assert result['results'][1]['status'] in ('partial', 'rejected')


def test_limits(api: Wire) -> None:
    for invalid in (CANCEL.replace(OTHER, OID), CANCEL + ' --order-id ' + OID):
        with pytest.raises(SystemExit):
            run(invalid)
    assert run(CANCEL.replace(OTHER, '../wrong')) == 1
    assert not api.calls
    api.reply(ONE, COST, {'write': {'refill_rate': 10, 'bucket_capacity': 1000}})
    assert run(CANCEL + ' ' + ' '.join(str(i) for i in range(19))) == 1
    api.reply(ONE, COST, {'write': {'refill_rate': 10, 'bucket_capacity': 3}})
    assert run(CANCEL) == 1
    api.reply(
        ONE,
        COST,
        {'write': {'refill_rate': 10, 'bucket_capacity': 4}},
        FIRST,
        {'order': LIVE | {'order_id': OTHER, 'exchange_index': 9}},
    )
    assert run(CANCEL) == 1
    assert all(c[0] == 'GET' for c in api.calls)
    assert not api.queue


def test_cancel_check(api: Wire) -> None:
    async def check() -> None:
        async with create_exchange('kalshi', product='prediction') as ex:
            result = await ex.trade.cancel_order(
                symbol=SYMBOL, subaccount=2, order_ids=(OID, OTHER), check=True
            )
            assert result.final['exchangeIndex'] == 2

    api.reply(ONE)
    asyncio.run(check())
    assert len(api.calls) == 1


PLACE = (
    PREFIX
    + 'trade place-batch-orders'
    + SCOPE
    + ' --unit contract --self-trade-prevention taker_at_cross --order bid 0.52 1.25 first --order ask 0.6 3 second'
)
BUY = {
    'client_order_id': 'first',
    'order_id': OID,
    'fill_count': '0.00',
    'remaining_count': '1.25',
    'ts_ms': 1777777777700,
}
SELL = {
    'client_order_id': 'second',
    'order_id': OTHER,
    'fill_count': '3.00',
    'remaining_count': '0.00',
    'ts_ms': 1777777777701,
    'average_fill_price': '0.6100',
    'average_fee_paid': '0.0200',
}
DENY = {'client_order_id': 'second', 'error': {'code': 'invalid_price', 'message': 'private'}}
OPEN = {'orders': [], 'cursor': ''}


def issued(*items: object) -> transport.Response:
    return transport.Response(201, json.dumps({'orders': items}).encode())


@pytest.mark.parametrize(
    ('reply', 'code'),
    [
        (issued(BUY, SELL), 0),
        (issued(BUY, DENY), 5),
        (issued(BUY, SELL | {'fill_count': '2', 'remaining_count': '1'}), 5),
        (issued(BUY, SELL | {'remaining_count': '1'}), 6),
        (issued(BUY, SELL | {'order_id': OID}), 6),
        (issued(BUY, DENY | {'order_id': OTHER}), 6),
        (issued(BUY, DENY | {'error': {'code': 'order_in_progress'}}), 6),
        (issued(BUY, DENY | {'error': {'code': 'request_timeout'}}), 6),
        (issued(SELL, BUY), 6),
        (issued(BUY), 6),
        (transport.Response(400, b'{"error":{"code":"invalid_order"}}'), 4),
        (TimeoutError(), 6),
    ],
)
def test_batch_create(
    api: Wire, capsys: pytest.CaptureFixture[str], reply: object, code: int
) -> None:
    api.reply(ONE, COST, LIMITS, OPEN, reply)
    assert run(PLACE) == code
    result = json.loads(capsys.readouterr().out)
    assert [v['clientId'] for v in result['lookups']] == ['first', 'second']
    assert 'private' not in str(result)
    assert api.calls[-1][:2] == ('POST', 'https://external-api.kalshi.com' + PATH)
    assert api.params(3)['subaccount'] == ['2']
    orders = api.body()['orders']
    assert isinstance(orders, list)
    assert [item['price'] for item in orders] == ['0.5200', '0.6000']
    assert [item['side'] for item in orders] == ['bid', 'ask']
    assert [item['count'] for item in orders] == ['1.25', '3.00']
    assert all(
        item['ticker'] == SYMBOL and item['subaccount'] == 2 and item['exchange_index'] == 2
        for item in orders
    )
    assert sum(c[0] == 'POST' for c in api.calls) == 1
    if code == 0:
        assert result['results'][1]['average_fee_paid'] == '0.0200'
        assert OTHER in result['results'][1]['lookup']


def test_place_guard(api: Wire) -> None:
    for cmd in (
        PLACE.replace('second', 'first'),
        PLACE.replace('bid', 'yes'),
        PLACE + ' --reduce-only',
        PLACE.replace('1.25', '1.251'),
        PLACE.replace('0.52 1.25', '0.52'),
    ):
        assert run(cmd) == 1
    assert not api.calls
    api.reply(ONE)
    assert run(PLACE.replace('0.52', '0.521'), '--check') == 1
    api.reply(ONE, COST, {'write': {'refill_rate': 10, 'bucket_capacity': 19}})
    assert run(PLACE) == 1
    api.reply(ONE, COST, LIMITS, {'orders': [LIVE | {'client_order_id': 'first'}]})
    assert run(PLACE) == 1
    api.reply(ONE, COST, LIMITS, OPEN | {'cursor': 'more'})
    assert run(PLACE) == 1
    assert all(c[0] == 'GET' for c in api.calls)
    assert not api.queue


def test_python_place(api: Wire) -> None:
    async def check() -> None:
        async with create_exchange('kalshi', product='prediction') as ex:
            result = await ex.trade.place_batch_orders(
                symbol=SYMBOL,
                subaccount=2,
                unit='contract',
                self_trade_prevention='maker',
                order=(('ask', '0.58', '1'), ('bid', '0.42', '1')),
                check=True,
            )
            refs = result.final['lookups']
            assert isinstance(refs, list)
            assert refs[0]['clientId'] != refs[1]['clientId']

    api.reply(ONE)
    asyncio.run(check())
    assert len(api.calls) == 1
