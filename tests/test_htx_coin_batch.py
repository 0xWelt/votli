"""One HTX Classic request per mutation, including partial or indeterminate responses."""

import json

import pytest

from votli.exchanges.htx.coin import CoinOrders

from tests import test_inverse as inv
from tests.helpers import run
from tests.rest_helpers import Wire
from tests.test_htx import BAR, TICK, ok
from tests.test_htx_coin_algo import SYM, P


PRE = (inv.SPEC['htx'], TICK, ok([BAR]))
ACCOUNT = ok([inv.HT | {'lever_rate': 5}])
CMD = (
    P
    + 'place-batch-orders'
    + SYM
    + ' --unit contract --margin-mode native --side buy --position-side long --order 100 1 --order 99 2'
)
A = {'index': 1, 'order_id': 11, 'client_order_id': 45}
B = {'index': 2, 'order_id': 12, 'client_order_id': 46}
ACTIVE = inv.HT | {'status': 3, 'order_id': 11}


@pytest.fixture
def api(monkeypatch: pytest.MonkeyPatch) -> Wire:
    ids = iter(['45', '46'] * 3)
    monkeypatch.setattr(CoinOrders, 'new_id', staticmethod(lambda: next(ids)))
    api = Wire(monkeypatch, 'htx', inv.HOSTS['htx'])
    api.login()
    return api


def test_batch(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    cmd = CMD + ' --time-in-force ioc'
    assert run(cmd, '') == 0
    preview = json.loads(capsys.readouterr().out)
    assert not api.calls
    api.reply(*PRE, ACCOUNT, ok({'success': [B, A], 'errors': []}))
    assert run(cmd) == 0
    results = json.loads(capsys.readouterr().out)['results']
    assert [i['ordId'] for i in results] == ['11', '12']
    assert all('--product coin_perpetual' in i['lookup'] for i in results)
    assert '/swap-api/v1/swap_batchorder?' in api.calls[-1][1]
    common = {
        'contract_code': 'BTC-USD',
        'direction': 'buy',
        'offset': 'open',
        'order_price_type': 'ioc',
    }
    assert preview['nativeOrders'] == [
        common | {'price': '100', 'volume': 1, 'client_order_id': 45},
        common | {'price': '99', 'volume': 2, 'client_order_id': 46},
    ]
    assert api.body() == {'orders_data': [i | {'lever_rate': 5} for i in preview['nativeOrders']]}


@pytest.mark.parametrize(
    ('reply', 'code'),
    [
        (ok({'success': [A], 'errors': [{'index': 2, 'err_code': 1067}]}), 5),
        (ok({'success': [A], 'errors': []}), 6),
        (ok({'success': [A, A], 'errors': []}), 6),
        (ok({'success': [A, B | {'order_id': 11}], 'errors': []}), 6),
        (ok({'success': [A, B | {'client_order_id': 45}], 'errors': []}), 6),
        (ok({'success': [A, B | {'contract_code': 'ETH-USD'}], 'errors': []}), 6),
        (ok({'success': [A, B | {'index': 0}], 'errors': []}), 6),
        (TimeoutError(), 6),
    ],
)
def test_no_replay(api: Wire, reply: object, code: int) -> None:
    api.reply(*PRE, ACCOUNT, reply)
    assert run(CMD) == code
    assert sum('/swap_batchorder?' in x[1] for x in api.calls) == 1


@pytest.mark.parametrize(
    ('success', 'code'), [('12,11', 0), ('11', 6), ('11,11', 6), ('11,12,13', 6)]
)
def test_cancel(api: Wire, success: str, code: int) -> None:
    api.reply(
        *PRE, ok([ACTIVE, ACTIVE | {'order_id': 12}]), ok({'successes': success, 'errors': []})
    )
    assert run(P + 'cancel-order' + SYM + ' --order-ids 11 12') == code
    assert api.body() == api.body(-2) == {'contract_code': 'BTC-USD', 'order_id': '11,12'}
    assert '/swap_cancel?' in api.calls[-1][1]


@pytest.mark.parametrize(
    ('kind', 'prefix'), [('ordinary', ''), ('trigger', 'trigger_'), ('tp-sl', 'tpsl_')]
)
def test_scoped_cancel(api: Wire, kind: str, prefix: str) -> None:
    item = ACTIVE if kind == 'ordinary' else ACTIVE | {'status': 2}
    api.reply(
        PRE[0],
        ok({'current_page': 1, 'orders': [item], 'total_size': 1}),
        ok({'successes': '11', 'errors': []}),
        ok({'current_page': 1, 'orders': [], 'total_size': 0}),
    )
    assert run(P + 'cancel-all-orders' + SYM + ' --order-kind ' + kind) == 0
    assert api.body(-2) == {'contract_code': 'BTC-USD'}
    assert '/swap-api/v1/swap_' + prefix + 'cancelall?' in api.calls[-2][1]
    assert api.calls[-1][1].split('?')[0] == api.calls[1][1].split('?')[0]


def test_no_cross_contract(api: Wire) -> None:
    api.reply(*PRE, ok([ACTIVE, ACTIVE | {'order_id': 12, 'contract_code': 'ETH-USD'}]))
    assert run(P + 'cancel-order' + SYM + ' --order-ids 11 12') == 1
    assert not any('/swap_cancel?' in x[1] for x in api.calls)
    assert run(CMD + ' --order 77 1 98 57', '') == 3
    assert run(CMD + ' --order 88 1' * 9, '') == 3
