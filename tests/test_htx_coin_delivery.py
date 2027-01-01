"""Delivery requests never borrow a record from another maturity."""

import json
from typing import TYPE_CHECKING
from unittest.mock import AsyncMock

import pytest

from votli.exchanges.htx import coin_algo, coin_history

from tests.fixtures import delivery as d
from tests.fixtures import htx_coin as a
from tests.fixtures import htx_coin as batch
from tests.fixtures import htx_coin as strategy
from tests.fixtures import htx_coin_history as h
from tests.fixtures.htx import BAR, TICK, ok, v5
from tests.helpers import run


if TYPE_CHECKING:
    from tests.rest_helpers import Wire


SYM = d.HTX_COIN
P = d.prefix(SYM)
S = ' --symbol ' + SYM
MATCH = {'contract_code': SYM, 'contract_type': 'quarter'}


@pytest.fixture
def api(monkeypatch: pytest.MonkeyPatch) -> Wire:
    conn = d.intercepted(monkeypatch, SYM)
    conn.login()
    for lib in (coin_algo, coin_history):
        monkeypatch.setattr(lib, 'recent', lambda: (h.BEGIN, h.END))
        monkeypatch.setattr(lib, 'sleep', AsyncMock())
    return conn


@pytest.mark.parametrize(
    ('command', 'path', 'item', 'extra'),
    [
        (
            'trade get-order-history',
            'hisorders',
            h.ORDER,
            {'contract_code': SYM, 'trade_type': 0, 'type': 1, 'status': '0'},
        ),
        ('trade get-fill-history', 'matchresults', h.FILL, {'contract': SYM, 'trade_type': 0}),
        ('account get-bills', 'financial_record_exact', h.BILL, {}),
    ],
)
def test_contract_history(
    api: Wire,
    command: str,
    path: str,
    item: dict[str, object],
    extra: dict[str, object],
    capsys: pytest.CaptureFixture[str],
) -> None:
    api.reply(v5([item | MATCH]), *[v5([])] * 4)
    assert run(P + command + S, '') == 0
    result = json.loads(capsys.readouterr().out)
    assert result['settle'] == 'BTC'
    assert result['product'] == d.COIN
    assert result['count'] == 1
    assert result['data'][0]['contract_code'] == SYM
    assert result['source'] == '/api/v3/contract_' + path
    assert api.body(0) == extra | {
        'symbol': 'BTC',
        'direct': 'prev',
        'start_time': h.END - coin_history.WINDOW,
        'end_time': h.END - 1,
    }
    assert api.body(1)['from_id'] == 82
    assert not api.queue


def test_filter_sibling(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    other = {'contract_code': 'BTC990628'}
    api.reply(
        v5([h.BILL | other]), v5([h.BILL | MATCH | {'query_id': 81, 'id': 65}]), *[v5([])] * 4
    )
    assert run(P + 'account get-bills' + S, '') == 0
    report = json.loads(capsys.readouterr().out)
    assert report['count'] == 1
    assert report['scope'] == 'contract_attributed'
    assert report['data'][0]['id'] == 65
    api.reply(v5([h.FILL | other]))
    assert run(P + 'trade get-fill-history' + S, '') == 1


@pytest.mark.parametrize(
    ('flag', 'row', 'kind'),
    [('', a.TP, 'tpsl'), (' --trigger', a.TRIGGER, 'trigger'), (' --trailing', a.TRACK, 'track')],
)
def test_strategy_family(
    api: Wire, flag: str, row: dict[str, object], kind: str, capsys: pytest.CaptureFixture[str]
) -> None:
    active = row | MATCH | {'status': 2}
    api.reply(a.page(active), a.page(), a.page(row | MATCH))
    assert run(P + 'trade get-open-algo-orders' + S + flag, '') == 0
    capsys.readouterr()
    assert run(P + 'trade get-algo-order' + S + ' --algo-id 22' + flag, '') == 0
    assert json.loads(capsys.readouterr().out)['data'][0]['algoId'] == '22'
    assert not api.queue
    for index, call in enumerate(api.calls):
        assert '/api/v1/contract_' + kind + '_' in call[1]
        assert api.body(index)['symbol'] == 'BTC'
        assert api.body(index)['contract_code'] == SYM


def test_history_sources(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    api.reply(a.page(a.TP | MATCH), a.page(), a.page())
    assert run(P + 'trade get-algo-order-history' + S, '') == 0
    report = json.loads(capsys.readouterr().out)
    assert report['count'] == 1
    assert all(s.startswith('/api/v1/contract_') for s in report['source'])


PRICES = [d.envelope(SYM, d.DATA[SYM]), TICK, ok([BAR])]
PROFILE = ok(
    [
        {
            'symbol': 'BTC',
            'lever_rate': 5,
            'positions': [MATCH | {'symbol': 'BTC', 'direction': 'buy', 'available': 3}],
        }
    ]
)


def dated(cmd: str) -> str:
    return cmd.replace('coin_perpetual', 'coin_futures').replace('BTC-USD', SYM)


@pytest.mark.parametrize(
    ('raw', 'method', 'steps'),
    [
        (batch.CMD, 'batchorder', [*PRICES, PROFILE]),
        (strategy.TP_REQ, 'tpsl_order', [*PRICES, PROFILE]),
        (strategy.UP, 'trigger_order', [*PRICES, PROFILE, *PRICES]),
        (strategy.TRAIL, 'track_order', [*PRICES, PROFILE, *PRICES]),
    ],
)
def test_orders(
    api: Wire, raw: str, method: str, steps: list[object], capsys: pytest.CaptureFixture[str]
) -> None:
    cmd = dated(raw)
    assert run(cmd, '') == 0
    assert not api.calls
    capsys.readouterr()
    api.reply(*steps, TimeoutError())
    assert run(cmd) == 6
    report = json.loads(capsys.readouterr().out)
    assert '--product coin_futures' in str(report)
    assert report['instId'] == SYM
    assert not api.queue
    assert sum('/contract_' + method + '?' in c[1] for c in api.calls) == 1
    assert '/api/v1/contract_' + method + '?' in api.calls[-1][1]
    assert SYM in str(api.body())
    assert all('/swap-api/' not in c[1] for c in api.calls)


ACTIVE: dict[str, object] = {'contract_code': SYM, 'symbol': 'BTC', 'order_id': 22, 'status': 3}
SIBLING: dict[str, object] = ACTIVE | {'contract_code': 'BTC990628', 'order_id': 23}
ACK = ok({'successes': '22', 'errors': []})


def test_cancel_many(api: Wire) -> None:
    cmd = P + 'trade cancel-order' + S + ' --order-ids 22 23'
    api.reply(*PRICES, ok([ACTIVE, SIBLING]))
    assert run(cmd) == 1
    assert all('/contract_cancel?' not in c[1] for c in api.calls)
    api.reply(
        *PRICES, ok([ACTIVE, ACTIVE | {'order_id': 23}]), ok({'successes': '23,22', 'errors': []})
    )
    assert run(cmd) == 0
    assert api.body() == {'symbol': 'BTC', 'order_id': '22,23'}


def test_cancel_one_stop(api: Wire) -> None:
    cmd = dated(strategy.CANCEL) + ' --trigger'
    api.reply(*PRICES, a.page(a.TRIGGER | MATCH | {'status': 2}), ACK)
    assert run(cmd) == 0
    assert api.body() == {'symbol': 'BTC', 'order_id': '22'}
    assert '/api/v1/contract_trigger_cancel?' in api.calls[-1][1]


@pytest.mark.parametrize(
    ('kind', 'name', 'entry'),
    [('ordinary', '', ''), ('trigger', 'trigger_', a.TRIGGER), ('tp-sl', 'tpsl_', a.TP)],
)
def test_cancel_one_expiry(api: Wire, kind: str, name: str, entry: object) -> None:
    if isinstance(entry, dict):
        before = a.page(entry | MATCH | {'status': 2})
        after = a.page()
    else:
        before = a.page(ACTIVE, SIBLING)
        after = a.page(SIBLING)
    api.reply(PRICES[0], before, ACK, after)
    assert run(P + 'trade cancel-all-orders' + S + ' --order-kind ' + kind) == 0
    assert not api.queue
    assert '/api/v1/contract_' + name + 'cancelall?' in api.calls[2][1]
    assert api.body(2)['contract_code'] == SYM
    assert len(api.calls) == 4


def test_empty_selected_expiry(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    api.reply(PRICES[0], a.page(SIBLING))
    assert run(P + 'trade cancel-all-orders' + S + ' --order-kind ordinary') == 0
    assert json.loads(capsys.readouterr().out)['status'] == 'unchanged'
    assert all('cancelall' not in c[1] for c in api.calls)


@pytest.mark.parametrize('duplicate', [True, False])
def test_later_expiry_page(api: Wire, monkeypatch: pytest.MonkeyPatch, *, duplicate: bool) -> None:
    monkeypatch.setattr('votli.exchanges.htx.coin.sleep', AsyncMock())
    others = [SIBLING | {'order_id': i + 100} for i in range(50)]
    api.reply(
        PRICES[0],
        a.page(*others, total=51),
        a.page(others[0] if duplicate else ACTIVE, n=2, total=51),
    )
    if not duplicate:
        api.reply(ACK, a.page(*others))
    assert run(P + 'trade cancel-all-orders' + S + ' --order-kind ordinary') == (
        1 if duplicate else 0
    )
    assert api.body(2) == {'symbol': 'BTC', 'page_size': 50, 'page_index': 2}
    assert not api.queue
    assert sum('cancelall?' in c[1] for c in api.calls) == (0 if duplicate else 1)
