"""A Kalshi queue observation never establishes that an order filled."""

import json
from typing import TYPE_CHECKING

import pytest

from votli.core import transport

from tests.fixtures.kalshi import DATA, EVENT, LIVE, OID, PREFIX, SCOPE, SYMBOL, connect, login
from tests.helpers import run


if TYPE_CHECKING:
    from votli.core.values import Row

    from tests.rest_helpers import Wire

SINGLE = PREFIX + 'trade get-order-queue-position' + SCOPE + ' --order-id ' + OID
MULTI = PREFIX + 'trade get-order-queue-positions --subaccount 2'
FILTER = ' --market-tickers ' + SYMBOL + ',OTHER'
EVENT_FILTER = ' --event-ticker ' + EVENT
ORDER = {'order': LIVE}
POS = {'queue_position_fp': '0.00'}
ENTRY = POS | {'market_ticker': SYMBOL, 'order_id': OID}
MISS = transport.Response(404, b'{}')


@pytest.fixture
def api(monkeypatch: pytest.MonkeyPatch) -> Wire:
    wire = connect(monkeypatch)
    login()
    return wire


def test_first_in_queue(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    api.reply(ORDER, POS, ORDER)
    assert run(SINGLE, '') == 0
    raw = capsys.readouterr().out
    assert 'private' not in raw
    result = json.loads(raw)
    assert result['state'] == 'resting'
    assert result['contractsAhead'] == '0.00'
    assert result['remaining_count_fp'] == '2.50'
    assert len(api.calls) == 3
    assert api.calls[1][1].endswith('/portfolio/orders/' + OID + '/queue_position')
    assert all(
        method == 'GET' and headers['KALSHI-ACCESS-SIGNATURE'] and not data
        for method, _, headers, data in api.calls
    )


def test_only_resting(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    canceled = {'order': LIVE | {'status': 'canceled', 'remaining_count_fp': '0.00'}}
    api.reply(
        canceled, ORDER, POS, canceled, ORDER, POS, {'order': LIVE | {'remaining_count_fp': '1.00'}}
    )
    for state in ('canceled', 'canceled', 'resting'):
        assert run(SINGLE, '') == 0
        result = json.loads(capsys.readouterr().out)
        assert result['contractsAhead'] is None
        assert result['state'] == state
    assert not api.queue


@pytest.mark.parametrize('replies', [[MISS], [ORDER, MISS], [ORDER, POS, MISS]])
def test_archived(api: Wire, replies: list[object]) -> None:
    api.reply(*replies)
    assert run(SINGLE, '') == 6


@pytest.mark.parametrize(
    'change',
    [
        {'market_ticker': 'OTHER'},
        {'order_id': 'other'},
        {'queue_position_fp': '-1.00'},
        {'queue_position_fp': '1.001'},
        {'queue_position_fp': 1},
        {'subaccount_number': 3},
    ],
)
def test_queue_mismatch(api: Wire, change: Row) -> None:
    api.reply(ORDER, POS | change)
    assert run(SINGLE, '') == 1
    assert len(api.calls) == 2


def test_two_market_filter(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    api.reply(
        {
            'queue_positions': [
                ENTRY,
                {'market_ticker': 'OTHER', 'order_id': 'next', 'queue_position_fp': '2.75'},
            ]
        }
    )
    assert run(MULTI + FILTER, '') == 0
    assert api.params() == {'subaccount': ['2'], 'market_tickers': [SYMBOL + ',OTHER']}
    assert '/portfolio/orders/queue_positions?' in api.calls[-1][1]
    result = json.loads(capsys.readouterr().out)
    assert result['count'] == 2
    assert result['data'][1]['contractsAhead'] == '2.75'


def test_event_filter(api: Wire) -> None:
    info = {'event': {'event_ticker': EVENT, 'series_ticker': 'EXAMPLE'}, 'markets': [DATA]}
    api.reply(
        info,
        {'queue_positions': [ENTRY]},
        info,
        {'queue_positions': [ENTRY | {'market_ticker': 'OTHER'}]},
    )
    assert run(MULTI + EVENT_FILTER, '') == 0
    assert api.params() == {'subaccount': ['2'], 'event_ticker': [EVENT]}
    assert run(MULTI + EVENT_FILTER, '') == 1


@pytest.mark.parametrize(
    'entries',
    [[ENTRY, ENTRY], [ENTRY | {'market_ticker': 'UNKNOWN'}], [ENTRY | {'status': 'canceled'}]],
)
def test_bad_listing(api: Wire, entries: list[object]) -> None:
    api.reply({'queue_positions': entries})
    assert run(MULTI + FILTER, '') == 1


@pytest.mark.parametrize(
    'extra', ['', FILTER + EVENT_FILTER, FILTER + ',OTHER', FILTER + ',bad/path']
)
def test_invalid_filters(api: Wire, extra: str) -> None:
    with pytest.raises(SystemExit) as exc:
        run(MULTI + extra, '')
    assert exc.value.code == 2
    assert not api.calls
