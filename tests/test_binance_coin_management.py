"""COIN-M native order actions and product-specific receipts."""

import json
from urllib.parse import urlsplit

import pytest

from tests.fixtures import binance_orders as archive
from tests.fixtures import cancel_all as cancel
from tests.fixtures import inverse as inv
from tests.fixtures.binance_coin import (
    AMEND,
    BATCH,
    CHANGE,
    DELETE,
    FRESH,
    INFO,
    ORDER,
    SECOND,
    START,
    P,
    S,
)
from tests.helpers import run
from tests.rest_helpers import Wire


@pytest.fixture
def api(monkeypatch: pytest.MonkeyPatch) -> Wire:
    wire = Wire(monkeypatch, 'binance', inv.HOSTS['binance'])
    wire.login()
    ids = iter(['coin123', 'coin234'])
    monkeypatch.setattr(
        'votli.products.derivatives.orders.Orders.new_id', staticmethod(lambda: next(ids))
    )
    return wire


@pytest.mark.parametrize(
    ('cmd', 'prep', 'method', 'route', 'response', 'expected'),
    [
        (
            BATCH,
            [[inv.BPOS], *FRESH],
            'POST',
            'batchOrders',
            [ORDER | {'price': '110', 'origQty': '5'}, {'code': -2019, 'msg': 'insufficient'}],
            5,
        ),
        (AMEND, [ORDER, ORDER, *FRESH], 'PUT', 'order', ORDER | {'price': '110'}, 0),
        (
            CHANGE,
            [ORDER, SECOND, ORDER, SECOND, *FRESH],
            'PUT',
            'batchOrders',
            [SECOND | {'price': '120'}, ORDER | {'price': '110', 'origQty': '8'}],
            0,
        ),
        (
            DELETE,
            [[ORDER, SECOND], [ORDER, SECOND]],
            'DELETE',
            'batchOrders',
            [item | {'status': 'CANCELED'} for item in (SECOND, ORDER)],
            0,
        ),
    ],
)
@pytest.mark.parametrize('timeout', [True, False])
def test_order_changes(
    api: Wire,
    *,
    cmd: str,
    prep: list[object],
    method: str,
    route: str,
    response: object,
    expected: int,
    timeout: bool,
    capsys: pytest.CaptureFixture[str],
) -> None:
    api.reply(*START, *prep, TimeoutError() if timeout else response)
    assert run(cmd) == (6 if timeout else expected)
    result = json.loads(capsys.readouterr().out)
    assert result['product'] == 'coin_perpetual'
    assert result['quantityUnit'] == 'contract'
    assert [(m, urlsplit(u).path) for m, u, _, _ in api.calls if m != 'GET'] == [
        (method, '/dapi/v1/' + route)
    ]
    assert not api.queue
    assert 'vt --venue binance --product coin_perpetual trade get-order' in str(result)
    params = api.params()
    if cmd == AMEND:
        assert params['price'] == ['110']
        assert params['quantity'] == ['10']
    elif cmd == DELETE:
        assert json.loads(params['orderIdList'][0]) == [12, 13]
    else:
        rows = json.loads(params['batchOrders'][0])
        assert [r['quantity'] for r in rows] == (['5', '8'] if cmd == BATCH else ['8', '10'])
        assert all(i['symbol'] == 'BTCUSD_PERP' and i['side'] == 'SELL' for i in rows)
        if cmd == BATCH:
            assert all(i['positionSide'] == 'SHORT' and 'reduceOnly' not in i for i in rows)


@pytest.mark.parametrize('kind', ['ordinary', 'algo'])
def test_cancel_scope(api: Wire, kind: str, capsys: pytest.CaptureFixture[str]) -> None:
    current = ORDER if kind == 'ordinary' else archive.CONDITION | archive.CM_SCOPE
    api.reply(INFO, [current], cancel.accepted('binance', kind), [])
    assert run(P + 'cancel-all-orders' + S + ' --order-kind ' + kind) == 0
    result = json.loads(capsys.readouterr().out)
    assert result['scopeEmpty']
    assert '--product coin_perpetual' in result['lookup']
    assert api.params(2)['symbol'] == ['BTCUSD_PERP']
    assert api.calls[2][0] == 'DELETE'
    assert urlsplit(api.calls[2][1]).path == '/dapi/v1/' + (
        'allOpenOrders' if kind == 'ordinary' else 'algoOpenOrders'
    )


@pytest.mark.parametrize(
    ('cmd', 'state'),
    [
        (AMEND, [ORDER, ORDER | {'origQty': '3'}]),
        (BATCH, [[inv.BPOS | {'marginType': 'isolated'}]]),
        (BATCH, [[inv.BPOS], {'symbols': [inv.BN | {'contractSize': 1}]}]),
        (DELETE, [[ORDER, SECOND], [ORDER]]),
    ],
)
def test_no_send_on_drift(api: Wire, cmd: str, state: list[object]) -> None:
    api.reply(*START, *state)
    assert run(cmd) == 1
    assert all(m == 'GET' for m, _, _, _ in api.calls)


def test_batch_boundaries(api: Wire) -> None:
    assert run(BATCH + ' --order 130 1' * 4, '') == 3
    assert run(DELETE + ' ' + ' '.join(str(i) for i in range(100, 109)), '') == 3
    assert not api.calls


def test_no_implicit_coin_quantity(api: Wire) -> None:
    for wrong in ('', '--unit base'):
        with pytest.raises(SystemExit):
            run(BATCH.replace('--unit contract', wrong), '')
    assert not api.calls


def test_unstable_margin_or_opposite_net_position(api: Wire) -> None:
    api.reply(
        INFO,
        inv.PRICE,
        inv.MARK,
        inv.CONFIG[0],
        {'dualSidePosition': False},
        [inv.BPOS | {'positionSide': 'BOTH', 'positionAmt': '3'}],
    )
    assert run(BATCH + ' --position-mode one-way') == 1
    assert all(m == 'GET' for m, _, _, _ in api.calls)


def test_wrong_batch_reference(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    api.reply(
        *START,
        [inv.BPOS],
        *FRESH,
        [
            ORDER | {'price': '110', 'origQty': '5'},
            SECOND | {'price': '120', 'origQty': '8', 'orderId': 12},
        ],
    )
    assert run(BATCH) == 6
    assert all(i['status'] == 'unknown' for i in json.loads(capsys.readouterr().out)['results'])
    assert sum(m == 'POST' for m, _, _, _ in api.calls) == 1
