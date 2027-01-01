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
