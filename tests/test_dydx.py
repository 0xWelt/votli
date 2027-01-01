"""No network, chain account or signer is needed for Indexer market tests."""

import asyncio
import json
from decimal import Decimal
from typing import TYPE_CHECKING

import pytest

from votli import create_exchange

from tests.fixtures.dydx import ASSET, DATE, META, PREFIX, SYMBOL, TICK, connect
from tests.helpers import run


if TYPE_CHECKING:
    from votli.core.values import Row

    from tests.rest_helpers import Wire


@pytest.fixture
def api(monkeypatch: pytest.MonkeyPatch) -> Wire:
    return connect(monkeypatch)


def test_discovery(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    older = TICK | {'ticker': 'OLD-USD', 'status': 'FINAL_SETTLEMENT', 'clobPairId': '2'}
    api.reply({'markets': {SYMBOL: TICK, 'OLD-USD': older}}, META)
    assert run(PREFIX + 'market get-instruments', '') == 0
    info = json.loads(capsys.readouterr().out)['data']
    assert len(info) == 1
    assert info[0]['clob_pair_id'] == 0
    assert info[0]['quote'] == 'USD'
    assert info[0]['settle'] == 'USDC'

    async def check() -> None:
        async with create_exchange('dydx', product='usdc_perpetual') as venue:
            spec = await venue.market.get_instrument(SYMBOL)
            assert spec.price_exponent == 5
            assert spec.step == Decimal('0.0001')

    asyncio.run(check())
    assert api.params() == {'ticker': [SYMBOL]}


@pytest.mark.parametrize(
    'update',
    [
        {'clobPairId': '-1'},
        {'stepBaseQuantums': 123},
        {'ticker': 'ETH-USD'},
        {'subticksPerTick': 2},
        {'atomicResolution': False},
        {'quantumConversionExponent': 10},
    ],
)
def test_invalid_market(api: Wire, update: Row) -> None:
    api.reply({'markets': {SYMBOL: TICK | update}})
    assert run(PREFIX + 'market get-instrument' + ASSET, '') == 1


def test_quotes(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    api.reply(META, META, META)
    for action in ('get-ticker', 'get-funding-rate', 'get-open-interest'):
        assert run(PREFIX + 'market ' + action + ASSET, '') == 0
        data = json.loads(capsys.readouterr().out)
        if action == 'get-ticker':
            assert data['oraclePrice'] == TICK['oraclePrice']
            assert 'last' not in data
        elif action == 'get-open-interest':
            assert data['openInterest'] == '1.333'
        else:
            assert data['data'][0]['rate'] == TICK['nextFundingRate']
            assert data['data'][0]['kind'] == 'indicative'
    assert run(PREFIX + 'market get-mark-price' + ASSET, '') == 3
    assert len(api.calls) == 3


def test_snapshot_and_history(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    for op, route, body in [
        (
            'get-order-book',
            'orderbooks/perpetualMarket',
            {'bids': [{'price': '3', 'size': '1'}], 'asks': [{'price': '4', 'size': '2'}]},
        ),
        (
            'get-recent-trades',
            'trades/perpetualMarket',
            {
                'trades': [
                    {'side': 'BUY', 'price': '2', 'size': '0.01', 'id': 'abcdef', 'createdAt': DATE}
                ]
            },
        ),
        (
            'get-funding-rate-history',
            'historicalFunding',
            {'historicalFunding': [{'ticker': SYMBOL, 'rate': '-0.000001', 'effectiveAt': DATE}]},
        ),
        (
            'get-candles',
            'candles/perpetualMarkets',
            {
                'candles': [
                    {
                        'ticker': SYMBOL,
                        'resolution': '1HOUR',
                        'startedAt': DATE,
                        'baseTokenVolume': '3',
                        'usdVolume': '5',
                        'open': '1',
                        'high': '2',
                        'low': '1',
                        'close': '2',
                    }
                ]
            },
        ),
    ]:
        api.reply(META, body)
        assert run(PREFIX + 'market ' + op + ASSET, '') == 0
        assert (
            api.calls[-1][1].split('?')[0]
            == 'https://indexer.dydx.trade/v4/' + route + '/' + SYMBOL
        )
        data = json.loads(capsys.readouterr().out)
        assert data['quantityUnit'] == 'base'
        assert data['instId'] == SYMBOL
        if op == 'get-candles':
            assert data['quoteUnit'] == 'USD'
            assert api.params()['resolution'] == ['1HOUR']
        if op == 'get-order-book':
            assert data['timestamp'] is None
    assert all(
        method == 'GET' and not body and headers == {'Accept': 'application/json'}
        for method, _, headers, body in api.calls
    )


def test_bad_history(api: Wire) -> None:
    entry = {'ticker': SYMBOL, 'rate': '0.01', 'effectiveAt': DATE}
    for values in (
        [entry, entry],
        [entry | {'ticker': 'ETH-USD'}],
        [entry | {'effectiveAt': DATE[:-1]}],
    ):
        api.reply(META, {'historicalFunding': values})
        assert run(PREFIX + 'market get-funding-rate-history' + ASSET, '') == 1


def test_wrong_scope(api: Wire) -> None:
    assert run('--venue dydx market get-ticker' + ASSET, '') == 3
    assert run(PREFIX + 'market get-instrument --symbol ../BTC-USD', '') == 1
    assert not api.calls


def test_candle_bounds(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    api.reply(META, {'candles': []})
    assert (
        run(
            PREFIX
            + 'market get-candles'
            + ASSET
            + ' --start-time 1704067200001 --end-time 1704070800000',
            '',
        )
        == 0
    )
    assert api.params()['fromISO'] == ['2024-01-01T00:00:00.001Z']
    assert api.params()['toISO'] == ['2024-01-01T00:59:59.999Z']
    assert json.loads(capsys.readouterr().out)['count'] == 0


def test_effective_cursor(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    cmd = (
        PREFIX
        + 'market get-funding-rate-history'
        + ASSET
        + ' --start-time 1704067200001 --end-time 1704067201000 --limit 2'
    )

    def rate(ms: int) -> Row:
        return {'ticker': SYMBOL, 'rate': '0.01', 'effectiveAt': f'2024-01-01T00:00:00.{ms:03d}Z'}

    api.reply(META, {'historicalFunding': [rate(3), rate(0)]})
    assert run(cmd, '') == 0
    result = json.loads(capsys.readouterr().out)
    assert api.params() == {'limit': ['2'], 'effectiveBeforeOrAt': ['2024-01-01T00:00:00.999Z']}
    assert result['count'] == 1
    assert not result['possiblyTruncated']
    api.reply(META, {'historicalFunding': [rate(3), rate(2)]})
    assert run(cmd, '') == 0
    assert json.loads(capsys.readouterr().out)['remainingWindows'] == [
        {'startMs': 1704067200001, 'endMs': 1704067200002}
    ]
    for events in (
        [rate(2), rate(3)],
        [rate(3), rate(3)],
        [rate(5), rate(3), rate(0)],
        [rate(1) | {'effectiveAt': DATE}],
    ):
        api.reply(META, {'historicalFunding': events})
        assert run(cmd, '') == 1
