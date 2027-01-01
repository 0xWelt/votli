"""Native Kalshi two-sided bid book and explicit settlement source."""

import asyncio
import json
from typing import TYPE_CHECKING

import pytest

from votli import create_exchange
from votli.core import transport

from tests.fixtures.kalshi import DATA, EVENT, KEY, ONE, PREFIX, SYMBOL, connect
from tests.helpers import run


if TYPE_CHECKING:
    from tests.rest_helpers import Wire

MARKET = PREFIX + 'market '
INFO = {'event_ticker': EVENT, 'series_ticker': 'KXEXAMPLE', 'title': 'Test event'}
BOOK = {
    'yes_dollars': [['0.6100', '7.25'], ['0.6500', '2.50']],
    'no_dollars': [['0.2100', '4.00'], ['0.2200', '1.12']],
}
PRINT = {
    'ticker': SYMBOL,
    'trade_id': 'trade-1',
    'count_fp': '1.01',
    'yes_price_dollars': '0.6500',
    'no_price_dollars': '0.3500',
    'taker_book_side': 'ask',
    'taker_outcome_side': 'no',
}


@pytest.fixture
def api(monkeypatch: pytest.MonkeyPatch) -> Wire:
    return connect(monkeypatch)


def test_catalog(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    api.reply(
        {'events': [INFO], 'cursor': 'c+'},
        {'event': INFO, 'markets': [DATA]},
        {'markets': [DATA], 'cursor': ''},
        ONE,
    )
    assert run(MARKET + 'get-events --state settled', '') == 0
    assert api.params()['status'] == ['settled']
    assert json.loads(capsys.readouterr().out)['nextCursor'] == 'c+'
    assert run(MARKET + 'get-event --event-id ' + EVENT, '') == 0
    result = json.loads(capsys.readouterr().out)
    assert result['markets'][0]['symbol'] == SYMBOL
    assert (
        run(
            MARKET
            + 'get-instruments --state all --event-id '
            + EVENT
            + ' --multivariate exclude --cursor x+',
            '',
        )
        == 0
    )
    assert api.params() == {
        'limit': ['20'],
        'event_ticker': [EVENT],
        'mve_filter': ['exclude'],
        'cursor': ['x+'],
    }
    result = json.loads(capsys.readouterr().out)
    assert result['data'][0]['exchange_index'] == 2
    assert result['nextCursor'] is None
    assert result['catalogScope'] == 'page'
    assert not result['firstPage']
    assert not result['hasNextPage']
    assert result['possiblyTruncated']

    async def inspect() -> None:
        async with create_exchange('kalshi', product='prediction') as venue:
            info = await venue.market.get_instrument(SYMBOL)
            assert info.symbol == SYMBOL
            assert info.select('no').label == 'NO'
            assert info.rules_primary == 'Test rules'

    asyncio.run(inspect())


def test_book(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    api.reply({'orderbook_fp': BOOK}, {'orderbook_fp': BOOK | {'no_dollars': []}})
    for empty in [False, True]:
        assert run(MARKET + 'get-order-book' + KEY + ' --limit 2', '') == 0
        result = json.loads(capsys.readouterr().out)
        assert result['yesBids'][0] == {'price': '0.6500', 'quantity': '2.50'}
        assert 'asks' not in result
        assert 'bids' not in result
        if empty:
            assert result['noBids'] == []
            assert result['warning']
        else:
            assert result['noBids'][0]['price'] == '0.2200'
        assert api.calls[-1][1].endswith('/markets/' + SYMBOL + '/orderbook?depth=2')


def test_ticker(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    api.reply(ONE, ONE)
    assert run(MARKET + 'get-ticker' + KEY, '') == 0
    result = json.loads(capsys.readouterr().out)
    assert result['yes_bid_dollars'] == '0.6100'
    assert result['no_bid_dollars'] == '0.2100'
    assert run(MARKET + 'get-open-interest' + KEY, '') == 0
    assert json.loads(capsys.readouterr().out)['openInterest'] == '12.25'


@pytest.mark.parametrize('state', ['determined', 'disputed', 'amended', 'finalized'])
def test_settled(api: Wire, capsys: pytest.CaptureFixture[str], state: str) -> None:
    api.reply(
        {
            'market': DATA
            | {'status': state, 'result': 'scalar', 'settlement_value_dollars': '0.5200'}
        }
    )
    assert run(MARKET + 'get-resolution' + KEY + ' --source historical', '') == 0
    assert api.calls[-1][1].endswith('/historical/markets/' + SYMBOL)
    result = json.loads(capsys.readouterr().out)
    assert result['state'] == state
    assert result['settled'] == (state == 'finalized')
    assert result['settlement_value_dollars'] == '0.5200'


def test_trades(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    api.reply(
        {'trades': [PRINT], 'cursor': 'next'}, {'trades': [PRINT | {'taker_outcome_side': 'yes'}]}
    )
    assert run(MARKET + 'get-recent-trades' + KEY, '') == 0
    assert api.params()['ticker'] == [SYMBOL]
    assert json.loads(capsys.readouterr().out)['data'][0]['taker_book_side'] == 'ask'
    assert run(MARKET + 'get-recent-trades' + KEY + ' --source historical', '') != 0


@pytest.mark.parametrize(
    'bad',
    [
        [['0.65', '1'], ['0.64', '2']],
        [['0.12', '1'], ['0.12', '2']],
        [[0.5, 10]],
        [['0.2', '0']],
        None,
    ],
)
def test_bad_ladder(api: Wire, bad: object) -> None:
    api.reply({'orderbook_fp': BOOK | {'yes_dollars': bad}})
    assert run(MARKET + 'get-order-book' + KEY, '') != 0


def test_errors(api: Wire) -> None:
    assert run(MARKET + 'get-instrument --symbol ../positions', '') != 0
    assert run(MARKET + 'get-order-book' + KEY + ' --limit 101', '') != 0
    assert not api.calls
    api.reply(
        {'market': DATA | {'ticker': 'OTHER'}},
        {'events': [INFO, INFO]},
        {'market': DATA | {'status': 'finalized'}},
        {'event': INFO, 'markets': [DATA | {'event_ticker': 'WRONG'}]},
        transport.Response(500, b'{}'),
    )
    assert run(MARKET + 'get-instrument' + KEY, '') != 0
    assert run(MARKET + 'get-events', '') != 0
    assert run(MARKET + 'get-resolution' + KEY, '') != 0
    assert run(MARKET + 'get-event --event-id ' + EVENT, '') != 0
    assert run(MARKET + 'get-instrument' + KEY, '') != 0
