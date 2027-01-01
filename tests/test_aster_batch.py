"""Intercept one externally signed V3 batch and every read."""

import asyncio
import json
from typing import TYPE_CHECKING
from urllib.parse import parse_qs

import pytest

from votli import create_exchange

from tests.fixtures.aster import (
    ASSET,
    CASH,
    ORDER,
    PERP,
    SYMBOL,
    USER,
    catalog,
    connect,
    endpoint,
    sign,
)
from tests.helpers import run


if TYPE_CHECKING:
    from unittest.mock import Mock

PREFIX = 'trade place-batch-orders' + ASSET + ' --unit base --side buy --position-side long '
BATCH = PREFIX + '--order-type limit --order 23.1 1 a1 --order 22 2 b2'
MODE = {'dualSidePosition': True}
A = ORDER | {
    'positionSide': 'LONG',
    'price': '23.10',
    'timeInForce': 'GTC',
    'executedQty': '0',
    'status': 'NEW',
    'clientOrderId': 'a1',
}
B = A | {'clientOrderId': 'b2', 'orderId': 23, 'origQty': '2', 'price': '22'}


@pytest.mark.parametrize(
    ('reply', 'code'),
    [
        ([A, B], 0),
        ([A, {'code': -2022, 'msg': 'private'}], 5),
        ([{'code': -2019}, {'code': -2010}], 4),
        ([A, B | {'executedQty': '1', 'status': 'PARTIALLY_FILLED'}], 5),
        ([A], 6),
        ([B, A], 6),
        ([A, B | {'price': '21'}], 6),
        ([A, B | {'orderId': A['orderId']}], 6),
        ([A, B | {'user': 'wrong'}], 6),
        (TimeoutError(), 6),
    ],
)
def test_outcomes(
    wire: Mock,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    reply: object,
    code: int,
) -> None:
    api = connect(monkeypatch, cash=False)
    cmd = PERP + BATCH + sign(wire)
    api.reply(catalog(), [], MODE, reply)
    assert run(cmd) == code
    result = json.loads(capsys.readouterr().out)
    assert 'private' not in str(result)
    assert len(result['lookups']) == 2
    assert result['lookups'][1].endswith('--client-id=b2')
    assert [c[0] for c in api.calls] == ['GET', 'GET', 'GET', 'POST']
    assert api.calls[-1][1] == endpoint(False) + 'batchOrders'
    sent = parse_qs(api.calls[-1][3].decode())
    assert json.loads(sent['batchOrders'][0]) == result['events'][0]['orders']
    assert ' ' not in sent['batchOrders'][0]
    assert len({api.params(1)['nonce'][0], api.params(2)['nonce'][0], sent['nonce'][0]}) == 3
    assert sent['signature'][0] not in str(result)
    if code == 0:
        assert [r['orderId'] for r in result['results']] == ['100008', '23']


def test_preflight(wire: Mock, monkeypatch: pytest.MonkeyPatch) -> None:
    api = connect(monkeypatch, cash=False)
    flags = sign(wire)
    assert run(PERP + BATCH + flags, '') == 0
    assert run(CASH + BATCH + flags) == 3
    assert run(PERP + BATCH.replace('b2', 'a1') + flags) == 1
    assert not api.calls
    api.reply(catalog())
    assert run(PERP + BATCH.replace('23.1', '23.17') + flags, '--check') == 1
    wire.credentials.assert_not_called()
    api.reply(catalog(), [A])
    assert run(PERP + BATCH + flags) == 1
    api.reply(catalog(), [], {'dualSidePosition': False})
    assert run(PERP + BATCH + flags) == 1
    assert not api.queue
    assert all(c[0] == 'GET' for c in api.calls)


def test_close_capacity(wire: Mock, monkeypatch: pytest.MonkeyPatch) -> None:
    api = connect(monkeypatch, cash=False)
    cmd = PERP + PREFIX.replace('buy', 'sell') + '--order-type market --order 1 a1 --order 2 b2'
    positions = [{'symbol': SYMBOL, 'positionSide': 'LONG', 'positionAmt': '3'}]
    api.reply(catalog(), [A | {'clientOrderId': 'other', 'side': 'SELL'}], MODE, positions)
    assert run(cmd + sign(wire)) == 1
    assert all(call[0] == 'GET' for call in api.calls)
    api.reply(
        catalog(),
        [],
        MODE,
        positions,
        [v | {'type': 'MARKET', 'side': 'SELL', 'price': '0'} for v in (A, B)],
    )
    assert run(cmd + sign(wire)) == 0
    assert api.calls[-1][0] == 'POST'


def test_python_batch(wire: Mock, monkeypatch: pytest.MonkeyPatch) -> None:
    api = connect(monkeypatch, cash=False)
    api.reply(catalog())

    async def invoke() -> None:
        async with create_exchange('aster') as ex:
            result = await ex.trade.place_batch_orders(
                address=USER,
                signer=USER,
                symbol=SYMBOL,
                side='buy',
                position_side='both',
                order_type='limit',
                unit='base',
                order=(('22', '1'), ('23', '1')),
                check=True,
            )
            assert result.final['instrumentChecked'] is True

    asyncio.run(invoke())
    wire.credentials.assert_not_called()
