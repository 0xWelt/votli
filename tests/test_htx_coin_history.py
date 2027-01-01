"""Classic HTX exact history, using synthetic private replies only."""

import json
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from votli.exchanges.htx import coin_history as history

from tests.fixtures import inverse as inv
from tests.fixtures.htx import v5
from tests.fixtures.htx_coin_history import BEGIN, BILL, DAY, END, FILL, ORDER, SYM
from tests.helpers import run
from tests.rest_helpers import Wire


@pytest.fixture
def api(monkeypatch: pytest.MonkeyPatch) -> Wire:
    api = Wire(monkeypatch, 'htx', inv.HOSTS['htx'])
    api.login()
    monkeypatch.setattr(history, 'recent', lambda: (BEGIN, END))
    monkeypatch.setattr(history, 'sleep', AsyncMock())
    return api


def command(op: str) -> str:
    return inv.prefix('htx') + op + ' --symbol ' + SYM + ' --export-dir .'


@pytest.mark.parametrize(
    ('op', 'name', 'record', 'params'),
    [
        ('trade get-fill-history', 'matchresults', FILL, {'trade_type': 0}),
        (
            'trade get-order-history',
            'hisorders',
            ORDER,
            {'trade_type': 0, 'type': 1, 'status': '0'},
        ),
        ('account get-bills', 'financial_record', BILL, {}),
    ],
)
def test_archive(
    api: Wire,
    capsys: pytest.CaptureFixture[str],
    op: str,
    name: str,
    record: dict[str, object],
    params: dict[str, object],
) -> None:
    api.reply(v5([record | {'private': 'omit'}]), *[v5([])] * 4)
    assert run(command(op), '') == 0
    result = json.loads(capsys.readouterr().out)
    assert result['product'] == 'coin_perpetual'
    assert (result['count'], result['settle'], result['startMs'], result['endMs']) == (
        1,
        'BTC',
        BEGIN,
        END,
    )
    path = f'/swap-api/v3/swap_{name}_exact'
    assert result['source'] == path
    assert len(api.calls) == 5
    assert all(
        x[0] == 'POST' and x[1].split('?')[0] == 'https://api.hbdm.com' + path for x in api.calls
    )
    assert api.body(0) == params | {
        'contract': SYM,
        'direct': 'prev',
        'start_time': END - 2 * DAY,
        'end_time': END - 1,
    }
    assert api.body(1) == api.body(0) | {'from_id': 82}
    assert 'from_id' not in api.body(2)
    assert api.body(4)['start_time'] == BEGIN
    assert api.body(4)['end_time'] == BEGIN + DAY - 1
    (item,) = json.loads(Path(result['file']).read_text())['data']
    assert 'private' not in item
    if name == 'hisorders':
        assert result['warning']
        assert item['ordId'] == '23'
        assert item['state'] == 'filled'
    else:
        assert item['id'] == record['id']


def test_match_id_can_repeat(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    api.reply(
        v5([FILL]),
        v5([FILL | {'id': '12-23-2', 'query_id': 80}]),
        v5([]),
        v5([]),
        v5([]),
        v5([FILL | {'id': '14-23-1', 'match_id': 14, 'create_date': BEGIN}]),
        v5([]),
    )
    assert run(command('trade get-fill-history'), '') == 0
    assert json.loads(capsys.readouterr().out)['count'] == 3
    assert api.body(2)['from_id'] == 80


@pytest.mark.parametrize(
    'bad',
    [
        {'contract_code': 'ETH-USD'},
        {'symbol': 'USDT'},
        {'query_id': 83},
        {'query_id': 82},
        {'id': '12-23-1'},
        {'create_date': END},
        {'create_date': BEGIN},
        {'order_id_str': '22'},
        {'trade_fee': 'nan'},
        {'trade_price': 0},
        {'match_id': None},
        {'id': ''},
    ],
)
def test_bad_tail(api: Wire, bad: dict[str, object]) -> None:
    api.reply(v5([FILL]), v5([FILL | {'id': '12-23-2', 'query_id': 81} | bad]))
    assert run(command('trade get-fill-history'), '') == 1
    assert len(api.calls) == 2
    assert not list(Path('.').glob('*.json'))
