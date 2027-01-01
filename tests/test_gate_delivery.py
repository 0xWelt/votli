"""Gate delivery API has no shared book or timerange API with perpetuals."""

import json
from pathlib import Path
from typing import TYPE_CHECKING
from unittest.mock import AsyncMock

import pytest

from votli.cex.gate import delivery_history as history

from tests import test_delivery as d
from tests.helpers import run


if TYPE_CHECKING:
    from tests.rest_helpers import Wire


SYM = d.GATE
P = d.prefix(SYM)
MS = 1700000000000
TIME = MS // 1000 - 1
ENTRY = {
    'id': 13,
    'contract': SYM,
    'status': 'finished',
    'create_time': TIME - 2,
    'finish_time': TIME,
    'size': 2,
    'price': '100',
}
TRIGGER = {
    'id': 27,
    'status': 'finished',
    'initial': {'contract': SYM, 'size': 2},
    'trigger': {'price': '100'},
    'create_time': TIME - 10,
    'finish_time': TIME,
    'trade_id': 13,
}
FILL = {
    'id': 62,
    'order_id': '13',
    'size': -2,
    'price': '100',
    'contract': SYM,
    'fee': '0.01',
    'create_time': TIME,
}
BILL = {'id': '56', 'contract': SYM, 'time': TIME, 'change': '1', 'type': 'pnl'}
CLOSED = {'contract': SYM, 'time': TIME, 'pnl': '1', 'side': 'short'}


@pytest.fixture
def api(monkeypatch: pytest.MonkeyPatch) -> Wire:
    api = d.intercepted(monkeypatch, SYM)
    api.login()
    monkeypatch.setattr(history.order_history, 'recent', lambda: (MS - 604800000, MS))
    monkeypatch.setattr(history, 'sleep', AsyncMock())
    monkeypatch.setattr(history, 'LIMIT', 2)
    return api


def command(op: str) -> str:
    return P + op + ' --symbol ' + SYM


@pytest.mark.parametrize(
    ('action', 'path', 'record'),
    [
        ('trade get-order-history', 'orders', ENTRY),
        ('trade get-algo-order-history', 'price_orders', TRIGGER),
        ('trade get-fill-history', 'my_trades', FILL),
        ('account get-position-history', 'position_close', CLOSED),
        ('account get-bills', 'account_book', BILL),
    ],
)
def test_archive(
    api: Wire, action: str, path: str, record: dict[str, object], capsys: pytest.CaptureFixture[str]
) -> None:
    api.reply([record | {'secret_field': 'omit'}])
    assert run(command(action), '') == 0
    result = json.loads(capsys.readouterr().out)
    assert result['count'] == 1
    assert result['settle'] == 'USDT'
    assert result['product'] == d.LINEAR
    assert 'omit' not in str(result)
    assert api.calls[0][1].split('?')[0].endswith('/delivery/usdt/' + path)
    if path == 'account_book':
        assert 'contract' not in api.params()
        assert result['scope'] == 'contract_attributed'
    else:
        assert api.params()['contract'] == [SYM]
    if path in ('orders', 'price_orders'):
        assert api.params()['status'] == ['finished']
    if path == 'price_orders':
        assert result['data'][0]['orderLookups'] == [
            'vt ' + command('trade get-order') + ' --order-id 13'
        ]


def test_followup(api: Wire) -> None:
    api.reply(TRIGGER)
    assert run(command('trade get-algo-order') + ' --algo-id 27', '') == 0
    assert api.calls[0][1].split('?')[0].endswith('/delivery/usdt/price_orders/27')


def test_pages(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    first = [FILL, FILL | {'id': 63}]
    api.reply(first, [FILL | {'id': 64, 'create_time': TIME - 864000}], first)
    assert run(command('trade get-fill-history'), '') == 0
    assert json.loads(capsys.readouterr().out)['count'] == 2
    assert [api.params(i)['offset'] for i in range(3)] == [['0'], ['2'], ['0']]


@pytest.mark.parametrize(
    ('action', 'pages'),
    [
        ('trade get-order-history', [[ENTRY | {'contract': 'BTC_USDT'}]]),
        ('trade get-algo-order-history', [[TRIGGER | {'settle': 'BTC'}]]),
        ('trade get-fill-history', [[FILL, FILL]]),
        ('trade get-fill-history', [[FILL, FILL | {'id': 63}], [], [FILL]]),
        ('account get-position-history', [[CLOSED, CLOSED]]),
        ('account get-position-history', [[CLOSED | {'pnl': 'invalid'}]]),
        ('account get-bills', [[BILL | {'time': TIME + 10}]]),
    ],
)
def test_incomplete(api: Wire, action: str, pages: list[object]) -> None:
    api.reply(*pages)
    assert run(command(action) + ' --export-dir .', '') == 1
    assert not list(Path.cwd().glob('vt-*.json'))


def test_attribution(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    api.reply([BILL | {'contract': None}])
    assert run(command('account get-bills'), '') == 0
    assert json.loads(capsys.readouterr().out)['count'] == 0


def test_ledger_split(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    early = BILL | {'id': '55', 'time': TIME - 6 * 86400}
    api.reply([early, BILL], [early], [BILL])
    assert run(command('account get-bills'), '') == 0
    assert json.loads(capsys.readouterr().out)['count'] == 2
    assert int(api.params(1)['to'][0]) + 1 == int(api.params(2)['from'][0])
    assert all('contract' not in api.params(i) for i in range(3))


def test_custom_close_window(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    api.reply([CLOSED])
    assert (
        run(
            command('account get-position-history')
            + f' --start-time {MS - 2000} --end-time {MS - 1000}',
            '',
        )
        == 0
    )
    assert json.loads(capsys.readouterr().out)['count'] == 0
    assert api.params() == {'contract': [SYM], 'limit': ['2']}
