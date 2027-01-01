"""Data API v2 end-of-day valuation and cursor scope, with an isolated wallet."""

import json
from typing import TYPE_CHECKING

import pytest

from tests.fixtures.polymarket import ASSET, CONDITION, PREFIX, SIGNER, connect
from tests.helpers import run


if TYPE_CHECKING:
    from votli.core.values import Row

    from tests.rest_helpers import Wire


DATE = '2025-01-31'
CMD = PREFIX + 'account get-positions-snapshot --address ' + SIGNER + ' --date ' + DATE
ITEM = {
    'asset': ASSET,
    'module': 1,
    'condition_id': CONDITION,
    'outcome': 'Up',
    'size': 3,
    'avg_price': 1.01,
    'price': 1.01,
    'price_source': 'basis',
    'cost_basis': 3.03,
    'value': 3.03,
}
TOTAL = {
    'date': DATE,
    'cut': '2025-02-01T00:00:00Z',
    'closed_block': 901,
    'positions': 1,
    'cost_basis': 3.03,
    'value': 3.03,
    'value_by_source': {'mark': 0, 'settlement': 0, 'basis': 3.03},
}
PAGING = {'limit': 100, 'offset': 0, 'has_more': False}
PAGE = {'data': [ITEM], 'summary': TOTAL, 'pagination': PAGING}


@pytest.fixture
def api(monkeypatch: pytest.MonkeyPatch) -> Wire:
    return connect(monkeypatch)


def test_closed_day(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    api.reply(PAGE)
    assert run(CMD, '') == 0
    assert len(api.calls) == 1
    assert api.calls[0][1].split('?')[0] == 'https://data-api.polymarket.com/v2/positions/snapshot'
    assert api.params() == {'user': [SIGNER], 'date': [DATE], 'limit': ['100']}
    out = json.loads(capsys.readouterr().out)
    assert out['cut'] == '2025-02-01T00:00:00+00:00'
    assert out['summary']['valueBySource']['basis'] == '3.03'
    assert out['minimumSizeExclusive'] == '0.1'
    assert out['data'][0]['asset'] == ASSET
    assert out['data'][0]['price'] == '1.01'
    assert out['data'][0]['conditionId'] == CONDITION


def test_cursor_totals_and_combo(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    paging = PAGING | {'limit': 1}
    api.reply(
        PAGE
        | {
            'summary': TOTAL | {'positions': 2},
            'pagination': paging | {'has_more': True, 'next_cursor': 'next+=/'},
        },
        {
            'data': [
                ITEM
                | {
                    'price_source': 'settlement',
                    'value': 0,
                    'price': 0,
                    'condition_id': None,
                    'outcome': None,
                    'module': 3,
                    'asset': '42',
                }
            ],
            'pagination': paging | {'offset': 1},
        },
    )
    assert run(CMD + ' --limit 1', '') == 0
    page = json.loads(capsys.readouterr().out)
    assert page['summary']['positions'] == 2
    assert run(CMD + ' --cursor ' + page['nextCursor'], '') == 0
    assert api.params() == {'user': [SIGNER], 'date': [DATE], 'cursor': ['next+=/']}
    last = json.loads(capsys.readouterr().out)
    assert 'summary' not in last
    assert last['possiblyTruncated']
    assert last['data'][0]['conditionId'] is None
    assert last['data'][0]['priceSource'] == 'settlement'


@pytest.mark.parametrize(
    'changes',
    [
        {'data': [ITEM, ITEM], 'summary': TOTAL | {'positions': 2}},
        {'summary': None},
        {'pagination': PAGING | {'has_more': True}},
        {'pagination': PAGING | {'offset': 2}},
        *(
            {'summary': TOTAL | v}
            for v in (
                {'positions': 2},
                {'date': '2025-01-01'},
                {'cut': '2025-02-01T12:00:00Z'},
                {'value': False},
            )
        ),
        *(
            {'data': [ITEM | v]}
            for v in (
                {'size': 0.1},
                {'price_source': 'mark'},
                {'price_source': 'unknown'},
                {'value': -1},
                {'asset': '0x1'},
                {'condition_id': 'bad'},
                {'proxy_wallet': 'bad'},
            )
        ),
    ],
)
def test_wrong_snapshot(api: Wire, changes: Row) -> None:
    api.reply(PAGE | changes)
    assert run(CMD, '') == 1


@pytest.mark.parametrize(
    'cmd',
    [
        CMD.replace(DATE, '2025-02-30'),
        CMD.replace(DATE, '2099-01-01'),
        CMD + ' --cursor bla --limit 1',
    ],
)
def test_offline(api: Wire, cmd: str) -> None:
    with pytest.raises(SystemExit) as exc:
        run(cmd, '')
    assert exc.value.code == 2
    assert not api.calls


def test_pagination_and_no_holdings(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    totals = TOTAL | {
        'positions': 0,
        'value': 0,
        'cost_basis': 0,
        'value_by_source': {'settlement': 0, 'mark': 0, 'basis': 0},
    }
    api.reply(
        PAGE | {'data': [], 'summary': totals},
        PAGE,
        PAGE
        | {
            'summary': None,
            'pagination': PAGING | {'offset': 100, 'has_more': True, 'next_cursor': 'cursor'},
        },
    )
    assert run(CMD, '') == 0
    assert json.loads(capsys.readouterr().out)['summary']['positions'] == 0
    assert run(CMD + ' --cursor cursor', '') == 1
    assert run(CMD + ' --cursor cursor', '') == 1
