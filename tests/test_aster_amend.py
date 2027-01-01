"""Single and batch limit edits retain existing IDs and never place replacements."""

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
    product,
    sign,
)
from tests.helpers import run


if TYPE_CHECKING:
    from unittest.mock import Mock

A = ORDER | {
    'orderId': 10,
    'positionSide': 'LONG',
    'reduceOnly': False,
    'price': '22',
    'timeInForce': 'GTC',
    'status': 'NEW',
    'executedQty': '0',
}
B = A | {
    'orderId': 11,
    'clientOrderId': 'test:2',
    'status': 'PARTIALLY_FILLED',
    'executedQty': '0.1',
}
AA = A | {'price': '23', 'origQty': '0.5'}
BB = B | {'price': '21', 'origQty': '0.8'}
ONE = 'trade amend-order' + ASSET + ' --unit base --price 23 --quantity 0.5 '
MANY = 'trade amend-batch-orders' + ASSET + ' --unit base --order 10 23 0.5 --order 11 21 0.8'


@pytest.mark.parametrize(
    ('selector', 'field'),
    [('--client-id test:1', 'origClientOrderId'), ('--order-id 10', 'orderId')],
)
def test_single(
    wire: Mock,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    selector: str,
    field: str,
) -> None:
    api = connect(monkeypatch, cash=False)
    api.reply(catalog(), [A], AA)
    assert run(PERP + ONE + selector + ' --side buy' + sign(wire)) == 0
    result = json.loads(capsys.readouterr().out)
    assert result['orderId'] == '10'
    assert result['nativeStatus'] == 'NEW'
    assert 'time priority' in result['events'][0]['warning']
    assert api.calls[-1][:2] == ('PUT', endpoint(False) + 'order')
    data = parse_qs(api.calls[-1][3].decode())
    assert data[field] == [selector.split()[1]]
    assert data['side'] == ['BUY']
    assert data['quantity'] == ['0.5']
    assert data['price'] == ['23']
    assert api.params(1)['nonce'] != data['nonce']


@pytest.mark.parametrize(
    ('reply', 'code'),
    [
        ([AA, BB], 5),
        ([AA, {'code': -2013, 'msg': 'private'}], 5),
        ([AA, BB | {'status': 'FILLED', 'executedQty': '0.8'}], 0),
        ([AA, BB | {'orderId': 10}], 6),
        ([BB, AA], 6),
        ([AA, BB | {'executedQty': '0'}], 6),
        ([AA, BB | {'price': '22'}], 6),
        ([AA, BB | {'signer': 'wrong'}], 6),
        ([AA], 6),
        (TimeoutError(), 6),
    ],
)
def test_batch(
    wire: Mock,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    reply: object,
    code: int,
) -> None:
    api = connect(monkeypatch, cash=False)
    api.reply(catalog(), [B, A], reply)
    assert run(PERP + MANY + sign(wire)) == code
    result = json.loads(capsys.readouterr().out)
    assert len(result['lookups']) == 2
    assert 'private' not in str(result)
    assert [c[0] for c in api.calls] == ['GET', 'GET', 'PUT']
    assert api.calls[-1][1] == endpoint(False) + 'batchOrders'
    data = parse_qs(api.calls[-1][3].decode())
    assert json.loads(data['batchOrders'][0]) == result['events'][0]['changes']
    assert result['events'][1]['current'][1]['executedQty'] == '0.1'


@pytest.mark.parametrize(
    'change',
    [
        {'status': 'FILLED'},
        {'type': 'MARKET'},
        {'origType': 'STOP'},
        {'pegPriceType': 'QUEUE_1'},
        {'side': 'SELL'},
        {'executedQty': '0.5', 'status': 'PARTIALLY_FILLED'},
        {'price': None},
    ],
)
def test_guard(wire: Mock, monkeypatch: pytest.MonkeyPatch, change: dict[str, object]) -> None:
    api = connect(monkeypatch, cash=False)
    api.reply(catalog(), [A | change])
    assert run(PERP + ONE + '--order-id 10 --side buy' + sign(wire)) == 1
    assert len(api.calls) == 2
    assert all(c[0] == 'GET' for c in api.calls)


def test_bounds(wire: Mock, monkeypatch: pytest.MonkeyPatch) -> None:
    api = connect(monkeypatch, cash=False)
    flags = sign(wire)
    assert run(CASH + MANY + flags) == 3
    assert run(PERP + MANY.replace('11 21', '10 21') + flags) == 1
    assert not api.calls
    item = product()
    assert isinstance(item['filters'], list)
    item['filters'].append(
        {'filterType': 'PERCENT_PRICE', 'multiplierUp': '1.10', 'multiplierDown': '0.90'}
    )
    api.reply({'symbols': [item]}, {'symbol': SYMBOL, 'markPrice': '20'})
    assert run(PERP + ONE + '--order-id 10 --side buy' + flags, '--check') == 1
    wire.credentials.assert_not_called()


def test_python_close(wire: Mock, monkeypatch: pytest.MonkeyPatch) -> None:
    api = connect(monkeypatch, cash=False)
    flags = sign(wire).split()
    api.reply(
        catalog(),
        [A | {'side': 'SELL'}],
        {'dualSidePosition': True},
        [{'symbol': SYMBOL, 'positionSide': 'LONG', 'positionAmt': '0.3'}],
    )
    assert run(PERP + ONE + '--order-id 10 ' + ' '.join(flags)) == 1
    assert not api.queue
    assert all(c[0] == 'GET' for c in api.calls)

    async def invoke() -> None:
        async with create_exchange('aster') as ex:
            result = await ex.trade.amend_batch_orders(
                symbol=SYMBOL,
                address=USER,
                signer=USER,
                unit='base',
                order=(('10', '20', '1'), ('11', '21', '2')),
            )
            assert result.final['status'] == 'preview'

    asyncio.run(invoke())
