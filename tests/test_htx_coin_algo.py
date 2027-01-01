"""V1 open and terminal strategies remain separate from regular executions."""

import json
from unittest.mock import AsyncMock

import pytest

from votli.exchanges.htx import coin_algo as algo

from tests import test_inverse as inv
from tests.helpers import run
from tests.rest_helpers import Wire
from tests.test_htx import ok


P = inv.prefix('htx') + 'trade '
SYM = ' --symbol BTC-USD'
HISTORY = P + 'get-algo-order-history' + SYM
LOOKUP = P + 'get-algo-order' + SYM + ' --algo-id 22'
BASE: dict[str, object] = {
    'symbol': 'BTC',
    'contract_code': 'BTC-USD',
    'direction': 'buy',
    'volume': 5,
    'created_at': inv.MS - 1,
    'update_time': inv.MS,
    'status': 6,
    'order_id': 22,
    'order_id_str': '22',
}
TRIGGER = BASE | {'trigger_price': 49000, 'offset': 'open'}
TP = TRIGGER | {'tpsl_order_type': 'tp', 'offset': 'close'}
TRACK = BASE | {'offset': 'close', 'callback_rate': 0.013, 'active_price': 41000}


def page(*items: dict[str, object], n: int = 1, total: int | None = None) -> dict[str, object]:
    count = total if total is not None else len(items)
    return ok(
        {
            'orders': items,
            'total_size': count,
            'total_page': (count + algo.SIZE - 1) // algo.SIZE,
            'current_page': n,
        }
    )


@pytest.fixture
def api(monkeypatch: pytest.MonkeyPatch) -> Wire:
    api = Wire(monkeypatch, 'htx', inv.HOSTS['htx'])
    api.login()
    monkeypatch.setattr(algo, 'recent', lambda: (inv.MS - 7 * 86400000, inv.MS))
    monkeypatch.setattr(algo, 'sleep', AsyncMock())
    return api


@pytest.mark.parametrize(
    ('flag', 'family', 'data'),
    [('', 'tpsl', TP), (' --trigger', 'trigger', TRIGGER), (' --trailing', 'track', TRACK)],
)
def test_select_family(
    api: Wire, capsys: pytest.CaptureFixture[str], flag: str, family: str, data: dict[str, object]
) -> None:
    api.reply(page(data | {'status': 2}), page(), page(data), page(data | {'status': 2}))
    assert run(LOOKUP + flag, '') == 0
    assert json.loads(capsys.readouterr().out)['data'][0]['status'] == 2
    assert run(LOOKUP + flag, '') == 0
    result = json.loads(capsys.readouterr().out)['data'][0]
    assert result['algoId'] == '22'
    assert result['family'] == family
    assert result['status'] == 6
    assert api.body()['create_date'] == 90
    assert run(P + 'get-open-algo-orders' + SYM + flag, '') == 0
    assert json.loads(capsys.readouterr().out)['scope'] == family + '_openorders'
    assert [x[1].split('?')[0].split('_')[-1] for x in api.calls] == [
        'openorders',
        'openorders',
        'hisorders',
        'openorders',
    ]
    assert all('/swap-api/v1/swap_' + family + '_' in x[1] for x in api.calls)
    assert all(api.body(n)['contract_code'] == 'BTC-USD' for n in range(4))


def test_bounded_history(
    api: Wire, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(algo, 'SIZE', 1)
    api.reply(
        page(TP | {'private': 'omit'}, total=2),
        page(
            TP | {'order_id': 23, 'order_id_str': '23', 'created_at': inv.MS - 8 * 86400000},
            n=2,
            total=2,
        ),
        page(TRIGGER),
        page(TRACK),
    )
    assert run(HISTORY, '') == 0
    result = json.loads(capsys.readouterr().out)
    assert result['count'] == 3
    assert len(result['source']) == 3
    assert [i['family'] for i in result['data']] == ['tpsl', 'trigger', 'track']
    assert 'private' not in result['data'][0]
    assert api.body(1) == {
        'contract_code': 'BTC-USD',
        'page_size': 1,
        'page_index': 2,
        'create_date': 8,
        'status': '0',
    }
    assert api.body()['trade_type'] == 0


@pytest.mark.parametrize(
    'bad',
    [
        {'symbol': 'ETH'},
        {'contract_code': 'BTC-USDT'},
        {'order_id_str': '2'},
        {'tpsl_order_type': 'other'},
        {'update_time': inv.MS - 2},
        {'status': 2},
    ],
)
def test_bad_history(api: Wire, bad: dict[str, object]) -> None:
    api.reply(page(TP | bad))
    assert run(HISTORY, '') == 1


@pytest.mark.parametrize(
    'last', [page(TP, n=2, total=2), page(TP, n=2, total=3), page(TP, n=1, total=2)]
)
def test_unstable_pages(
    api: Wire, monkeypatch: pytest.MonkeyPatch, last: dict[str, object]
) -> None:
    monkeypatch.setattr(algo, 'SIZE', 1)
    data = last['data']
    assert isinstance(data, dict)
    data['total_page'] = data['total_size']
    api.reply(page(TP, total=2), last)
    assert run(HISTORY, '') == 1
    assert len(api.calls) == 2
