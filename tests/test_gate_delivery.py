"""Gate delivery API has no shared book or timerange API with perpetuals."""

import json
from pathlib import Path
from typing import TYPE_CHECKING
from unittest.mock import AsyncMock

import pytest

from votli.exchanges.gate import dated_history as history

from tests.fixtures import delivery as d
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


PRE = [d.DATA[SYM], [d.GATE_TICK]]
NET = ' --position-mode one-way'
SHORT = NET + ' --margin-mode cross --position-side short'
PROTECT = (
    command('trade place-algo-order')
    + SHORT
    + ' --unit contract --quantity 2 --sl 110 --sl-limit 112'
)
UP = (
    command('trade place-trigger-order')
    + SHORT
    + ' --side sell --unit contract --quantity 2 --trigger-type mark --trigger-price 112 --trigger-direction up --order-type limit --price 111'
)
CLOSE = command('trade close-position') + SHORT
CANCEL = command('trade cancel-algo-order') + NET + ' --algo-id 27'


@pytest.mark.parametrize(('cmd', 'size', 'price'), [(PROTECT, 2, '112'), (UP, -2, '111')])
def test_native_price_entry(
    api: Wire, cmd: str, size: int, price: str, capsys: pytest.CaptureFixture[str]
) -> None:
    from votli.core import transport

    api.reply(*PRE, d.ACCOUNT, d.POSITION)
    if cmd == UP:
        api.reply(*PRE)
    api.reply(transport.Response(201, b'{"id":27,"id_string":"27"}'))
    assert run(cmd) == 0
    info = json.loads(capsys.readouterr().out)
    assert 'vt ' + command('trade get-algo-order') + ' --algo-id 27' in str(info)
    order = api.body()['initial']
    assert order == {
        'size': size,
        'contract': SYM,
        'price': price,
        'tif': 'gtc',
        'reduce_only': cmd == PROTECT,
    }
    assert '/delivery/usdt/price_orders' in api.calls[-1][1]
    assert all('/delivery/usdt/' in x[1] for x in api.calls)
    assert sum(m == 'POST' for m, *_ in api.calls) == 1
    assert not api.queue


@pytest.mark.parametrize(
    ('kind', 'item', 'path'), [('ordinary', ENTRY, 'orders'), ('algo', TRIGGER, 'price_orders')]
)
def test_scope(api: Wire, kind: str, item: dict[str, object], path: str) -> None:
    api.reply(PRE[0], [item | {'status': 'open'}], [item | {'finish_as': 'cancelled'}], [])
    assert run(command('trade cancel-all-orders') + ' --order-kind ' + kind) == 0
    assert api.calls[2][0] == 'DELETE'
    assert api.params(2) == {'contract': [SYM]}
    assert api.calls[2][1].split('?')[0].endswith('/delivery/usdt/' + path)
    assert not api.queue


def test_cancel_one(api: Wire) -> None:
    api.reply(*PRE, d.ACCOUNT, TRIGGER | {'status': 'open'}, TRIGGER | {'finish_as': 'cancelled'})
    assert run(CANCEL) == 0
    assert api.calls[-1][0] == 'DELETE'
    assert '/delivery/usdt/price_orders/27' in api.calls[-1][1]


def test_full_close(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    api.reply(d.DATA[SYM], d.ACCOUNT, d.POSITION, TimeoutError())
    assert run(CLOSE) == 6
    assert '/delivery/usdt/orders' in api.calls[-1][1]
    assert api.body()['size'] == 0
    assert api.body()['close'] is True
    assert api.body()['tif'] == 'ioc'
    assert api.body()['price'] == '0'
    assert api.body()['contract'] == SYM
    assert '--product usdt_futures account get-positions' in str(
        json.loads(capsys.readouterr().out)
    )
    assert len(api.calls) == 4


@pytest.mark.parametrize(
    'change',
    [{'leverage': '3'}, {'size': 3}, {'contract': 'BTC_USDT'}, {'pos_margin_mode': 'isolated'}],
)
def test_close_scope(api: Wire, change: dict[str, object]) -> None:
    api.reply(d.DATA[SYM], d.ACCOUNT, d.POSITION | change)
    assert run(CLOSE) == 1
    assert all(m == 'GET' for m, *_ in api.calls)


def test_no_mixed_products(api: Wire) -> None:
    api.reply(*PRE, d.ACCOUNT, d.POSITION | {'size': -1})
    assert run(PROTECT) == 1
    assert run(PROTECT.replace(NET, ''), '') == 3
    assert run(PROTECT + ' --tp 70', '') == 3
    assert all(m == 'GET' for m, *_ in api.calls)


@pytest.mark.parametrize(('remaining', 'code'), [(0, 0), (-1, 6)])
def test_full_exit_requires_flat(
    api: Wire,
    remaining: int,
    code: int,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from uuid import UUID

    monkeypatch.setattr('votli.products.derivatives.close.uuid4', lambda: UUID('a' * 32))
    ack = ENTRY | {'text': 't-' + 'a' * 24, 'is_close': True, 'size': 0}
    api.reply(d.DATA[SYM], d.ACCOUNT, d.POSITION, ack, d.POSITION | {'size': remaining})
    assert run(CLOSE) == code
    result = json.loads(capsys.readouterr().out)
    assert result['positionFlat'] == (not remaining)
    assert result['orderLookup'] == 'vt ' + command('trade get-order') + ' --order-id 13'
    assert sum(m == 'POST' for m, *_ in api.calls) == 1
