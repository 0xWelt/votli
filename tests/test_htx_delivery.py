"""V5 linear delivery management with exact synthetic series."""

import json

import pytest

from votli.exchanges.htx.trade import HTXOrders

from tests.fixtures import delivery as d
from tests.fixtures import htx as actions
from tests.fixtures import htx as batch
from tests.fixtures import htx_strategies as algo
from tests.fixtures.htx import BAR, MODE, ORDER, TICK, ok, v5
from tests.helpers import run
from tests.rest_helpers import Wire


SYM = d.HTX_USDT
PREFIX = '--product usdt_futures '
PREFLIGHT = [ok([d.DATA[SYM]]), TICK, ok([BAR])]
SCOPE = {'contract_code': SYM, 'contract_type': 'quarter', 'margin_mode': 'cross'}
CURRENT = v5([algo.LONG | SCOPE])
STRATEGY = v5([algo.ALGO | SCOPE])
ORD = ORDER | SCOPE
CANCEL = PREFIX + '--venue htx trade cancel-order --symbol ' + SYM + ' --order-ids 12 13'


@pytest.fixture
def api(monkeypatch: pytest.MonkeyPatch) -> Wire:
    ids = iter(['45', '46', '47', '48'])
    monkeypatch.setattr(HTXOrders, 'new_id', staticmethod(lambda: next(ids)))
    api = Wire(monkeypatch, 'htx', 'api.hbdm.com')
    api.login()
    return api


def contract(cmd: str) -> str:
    return PREFIX + cmd.replace('BTC-USDT', SYM)


@pytest.mark.parametrize(
    ('cmd', 'steps', 'path'),
    [
        (batch.CMD, [*PREFLIGHT, v5(MODE)], 'trade/batch_orders'),
        (actions.CLOSE, [PREFLIGHT[0], v5(MODE), CURRENT], 'trade/position'),
        (actions.CANCEL + 'ordinary', [PREFLIGHT[0], v5([ORD])], 'trade/cancel_all_orders'),
        (algo.PROTECT + ' --sl 80', [*PREFLIGHT, v5(MODE), CURRENT], 'algo/order'),
        (algo.CANCEL + ' --algo-type sl', [*PREFLIGHT, v5(MODE), STRATEGY], 'algo/cancel_orders'),
        (algo.TRAIL, [*PREFLIGHT, v5(MODE), CURRENT, *PREFLIGHT], 'algo/order'),
        (algo.BUY, [*PREFLIGHT, v5(MODE), *PREFLIGHT], 'algo/order'),
    ],
)
def test_v5_delivery(
    api: Wire, cmd: str, steps: list[object], path: str, capsys: pytest.CaptureFixture[str]
) -> None:
    command = contract(cmd)
    assert run(command, '') == 0
    assert not api.calls
    capsys.readouterr()
    api.reply(*steps, TimeoutError())
    assert run(command) == 6
    result = json.loads(capsys.readouterr().out)
    assert result['product'] == d.LINEAR
    assert '--product usdt_futures ' in str(result)
    assert SYM in str(api.body())
    assert '/v5/' + path + '?' in api.calls[-1][1]
    assert api.params(0)['business_type'] == ['futures']
    assert sum(m == 'POST' for m, *_ in api.calls) == 1
    assert not api.queue


@pytest.mark.parametrize(
    ('items', 'code'),
    [
        ([{'order_id': '13', 'code': 200}, {'order_id': '12', 'code': 200}], 0),
        ([{'order_id': '13', 'code': 1067}, {'order_id': '12', 'code': 200}], 5),
        ([{'order_id': '13', 'code': 200}], 6),
        ([{'order_id': '13', 'code': 200}] * 2, 6),
        (
            [
                {'order_id': '12', 'code': 200},
                {'order_id': '13', 'code': 200, 'contract_code': 'BTC-USDT'},
            ],
            6,
        ),
    ],
)
def test_cancel_many(api: Wire, items: list[dict[str, object]], code: int) -> None:
    api.reply(*PREFLIGHT, v5(MODE), v5(ORD), v5(ORD | {'order_id': '13'}), v5(items))
    assert run(CANCEL) == code
    assert '/v5/trade/cancel_batch_orders?' in api.calls[-1][1]
    assert api.body() == {'contract_code': SYM, 'order_id': ['12', '13']}
    assert sum(m == 'POST' for m, *_ in api.calls) == 1


def test_wrong_book(api: Wire) -> None:
    assert run(contract(actions.CLOSE).replace('cross', 'isolated'), '') == 3
    assert run(CANCEL + ' 14 15 16 17 18 19 20 21 22', '') == 3
    assert not api.calls
    api.reply(*PREFLIGHT, v5(MODE), v5(ORD), v5(ORD | {'order_id': '13', 'contract_type': 'swap'}))
    assert run(CANCEL) == 1
    assert all(m == 'GET' for m, *_ in api.calls)
    api.reply(STRATEGY, v5([algo.ALGO]))
    assert run(contract(algo.LOOKUP + ' --algo-type sl'), '') == 0
    assert run(contract(algo.LOOKUP + ' --algo-type sl'), '') == 1


def test_swap_bulk_scope(api: Wire) -> None:
    command = CANCEL.removeprefix(PREFIX).replace(SYM, 'BTC-USDT')
    api.reply(
        *batch.PREFLIGHT,
        v5(MODE),
        v5(ORDER),
        v5(ORDER | {'order_id': '13'}),
        v5([{'order_id': '13', 'code': 200}, {'order_id': '12', 'code': 200}]),
    )
    assert run(command) == 0
    assert api.body() == {'contract_code': 'BTC-USDT', 'order_id': ['12', '13']}
    assert not api.queue
