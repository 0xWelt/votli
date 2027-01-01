"""Signed Aster cancellations. Fixed ID sets and symbol-wide requests never substitute."""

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
    prefix,
    sign,
)
from tests.helpers import run


if TYPE_CHECKING:
    from unittest.mock import Mock


BATCH = 'trade cancel-order' + ASSET + ' --order-ids 10 11'
ALL = 'trade cancel-all-orders' + ASSET + ' --order-kind all'
A = ORDER | {'positionSide': 'LONG', 'orderId': 10}
B = A | {'orderId': 11, 'clientOrderId': 'test:2'}
C = A | {'orderId': 12, 'clientOrderId': 'test:3'}
CA = A | {'status': 'CANCELED'}
CB = B | {'status': 'CANCELED'}


@pytest.mark.parametrize(
    ('reply', 'remaining', 'code'),
    [
        ([CB, CA], [C], 0),
        ([CA, {'code': -2011, 'msg': 'private'}], [B, C], 5),
        ([CA], [B], 6),
        ([CA, CA], [], 6),
        ([CA, CB], [B], 6),
        ([CA, CB | {'user': 'unrelated'}], [], 6),
        ([CA, CB], TimeoutError(), 6),
    ],
)
def test_batch(
    wire: Mock,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    reply: object,
    remaining: object,
    code: int,
) -> None:
    api = connect(monkeypatch, cash=False)
    flags = sign(wire)
    api.reply(catalog(), [A, B, C], reply, remaining)
    assert run(PERP + BATCH + flags) == code
    output = capsys.readouterr()
    result = json.loads(output.out)
    assert 'private' not in output.out
    assert [c[0] for c in api.calls] == ['GET', 'GET', 'DELETE', 'GET']
    assert api.calls[2][1] == endpoint(False) + 'batchOrders'
    sent = parse_qs(api.calls[2][3].decode())
    assert sent['orderIdList'] == ['[10,11]']
    assert sent['symbol'] == [SYMBOL]
    assert sent['nonce'] == [flags.split()[-1]]
    assert len({sent['nonce'][0], api.params(1)['nonce'][0], api.params(3)['nonce'][0]}) == 3
    assert sent['signature'][0] not in output.out + output.err
    if code == 0:
        assert result['scopeEmpty'] is True
        assert [v['orderId'] for v in result['results']] == ['10', '11']
    if code == 5:
        assert [v['status'] for v in result['results']] == ['accepted', 'rejected']
        assert result['remainingOrderIds'] == ['11']


@pytest.mark.parametrize(
    ('cash', 'left', 'code'), [(True, False, 0), (False, False, 0), (False, True, 5)]
)
def test_symbol_scope(
    wire: Mock,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    *,
    cash: bool,
    left: bool,
    code: int,
) -> None:
    api = connect(monkeypatch, cash=cash)
    cmd = prefix(cash) + ALL + sign(wire)
    assert run(cmd, '') == 0
    assert json.loads(capsys.readouterr().out)['scope'] == 'symbol'
    assert not api.calls
    api.reply(catalog(cash=cash), [ORDER if cash else A], {'code': 200}, [C] if left else [])
    assert run(cmd) == code
    assert api.calls[2][1] == endpoint(cash) + 'allOpenOrders'
    assert set(parse_qs(api.calls[2][3].decode())) == {
        'symbol',
        'user',
        'signer',
        'nonce',
        'signature',
    }
    assert json.loads(capsys.readouterr().out)['scopeEmpty'] is not left


def test_bad_scope(wire: Mock, monkeypatch: pytest.MonkeyPatch) -> None:
    api = connect(monkeypatch, cash=False)
    flags = sign(wire)
    assert run(CASH + BATCH + flags) == 3
    for invalid in (
        '10 10',
        '10',
        '0 11',
        '10 11 --client-id leg',
        '10 11 --order-id 10',
        '10 9223372036854775808',
        '1 2 3 4 5 6 7 8 9 10 11',
    ):
        with pytest.raises(SystemExit):
            run(PERP + BATCH.replace('10 11', invalid) + flags)
    assert not api.calls
    wire.credentials.assert_not_called()
    for pending in (
        [],
        [A],
        [A, A],
        [A, B | {'signer': 'unrelated'}],
        [A, B | {'symbol': 'OTHER'}],
    ):
        api.reply(catalog(), pending)
        assert run(PERP + BATCH + flags) == 1
    assert all(call[0] == 'GET' for call in api.calls)


def test_lost_reply(wire: Mock, monkeypatch: pytest.MonkeyPatch) -> None:
    api = connect(monkeypatch, cash=False)
    api.reply(catalog(), [A, B], TimeoutError())
    assert run(PERP + BATCH + sign(wire)) == 6
    assert [c[0] for c in api.calls] == ['GET', 'GET', 'DELETE']


def test_python_check(monkeypatch: pytest.MonkeyPatch, wire: Mock) -> None:
    api = connect(monkeypatch, cash=False)
    api.reply(catalog())

    async def invoke() -> None:
        async with create_exchange('aster') as ex:
            result = await ex.trade.cancel_order(
                symbol=SYMBOL, address=USER, signer=USER, order_ids=('10', '11'), check=True
            )
            assert result.final['path'] == 'batchOrders'
            assert result.final['scope'] == 'order_ids'

    asyncio.run(invoke())
    assert len(api.calls) == 1
    wire.credentials.assert_not_called()
