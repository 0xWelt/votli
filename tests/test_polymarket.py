"""Gamma v1 and v2 may advertise different assets for the same outcome."""

import asyncio
import json
from typing import TYPE_CHECKING

import pytest

from votli import create_exchange
from votli.core import transport

from tests.fixtures.polymarket import (
    ASK,
    ASSET,
    BID,
    BOOK,
    CONDITION,
    KEY,
    LEGACY,
    MARKET,
    OUTCOME,
    RECORD,
    connect,
)
from tests.helpers import run


if TYPE_CHECKING:
    from votli.core.values import Row

    from tests.rest_helpers import Wire


@pytest.fixture
def api(monkeypatch: pytest.MonkeyPatch) -> Wire:
    return connect(monkeypatch)


def test_page(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    child = RECORD | {'id': '28', 'version': 'v3'}
    event = {'id': '8', 'title': 'Hourly', 'markets': [RECORD, child], 'closed': False}
    api.reply({'events': [event], 'next_cursor': 'ab+c='}, event, {'markets': [RECORD, child]})
    assert run(MARKET + 'get-events --limit 1', '') == 0
    data = json.loads(capsys.readouterr().out)
    assert data['data'][0]['markets'] == ['27', '28']
    assert data['nextCursor'] == 'ab+c='
    assert api.params()['closed'] == ['false']
    assert run(MARKET + 'get-event --event-id 8', '') == 0
    data = json.loads(capsys.readouterr().out)
    assert data['markets'][0]['symbol'] == '27'
    assert 'warning' in data['markets'][1]
    assert run(MARKET + 'get-instruments --cursor ab+c= --state all', '') == 0
    data = json.loads(capsys.readouterr().out)
    assert data['data'][0]['outcomes'][0] == {'id': ASSET, 'label': 'Up', 'price': '0.4'}
    assert data['nextCursor'] is None
    assert api.params()['after_cursor'] == ['ab+c=']
    assert 'closed' not in api.params()


@pytest.mark.parametrize(
    ('version', 'asset', 'state'), [('v1', LEGACY, 'disputed'), ('v2', ASSET, 'active')]
)
def test_versions(api: Wire, version: str, asset: str, state: str) -> None:
    api.reply(RECORD | {'version': version})

    async def inspect() -> None:
        async with create_exchange('polymarket', product='prediction') as venue:
            info = await venue.market.get_instrument('27')
            assert info.select(asset).label == 'Up'
            assert info.resolution == state
            assert info.minimum == '5'
            assert info.tick == '0.01'
            assert info.condition_id == CONDITION

    asyncio.run(inspect())


def test_resolution(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    closed = RECORD | {'closed': True, 'outcomePrices': '["1","0"]'}
    api.reply(
        closed,
        closed | {'resolutionStatus': 'resolved'},
        closed | {'version': 'v1', 'umaResolutionStatus': None},
    )
    for state in [False, True, None]:
        assert run(MARKET + 'get-resolution' + KEY, '') == 0
        data = json.loads(capsys.readouterr().out)
        assert data['resolved'] is state
        assert data['rules'] == 'Based on the close.'
        assert data['source'] == ('umaResolutionStatus' if state is None else 'resolutionStatus')


def test_depth(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    api.reply(RECORD, BOOK, RECORD, BOOK | {'asks': []})
    assert run(MARKET + 'get-order-book' + KEY + OUTCOME + ' --limit 1', '') == 0
    data = json.loads(capsys.readouterr().out)
    assert data['bids'] == [{'price': '0.41', 'quantity': '8.25'}]
    assert data['asks'] == [{'price': '0.61', 'quantity': '9'}]
    assert data['label'] == 'Up'
    assert data['outcome'] == ASSET
    assert [c[1] for c in api.calls] == [
        'https://gamma-api.polymarket.com/markets/27',
        'https://clob.polymarket.com/book?token_id=' + ASSET,
    ]
    assert run(MARKET + 'get-ticker' + KEY + OUTCOME, '') == 0
    data = json.loads(capsys.readouterr().out)
    assert data['last'] == '0.44'
    assert data['ask'] is None
    assert 'warning' in data


@pytest.mark.parametrize(
    'change',
    [
        {'version': None},
        {'version': 'v3'},
        {'positionIds': None},
        {'positionIds': ['1', '1']},
        {'positionIds': ['1', 2]},
        {'positionIds': [str(2**256), '2']},
        {'id': '28'},
        {'conditionId': 'no'},
        {'outcomes': '["A","A"]'},
        {'outcomes': '["A"]'},
        {'outcomePrices': '["2","0"]'},
        {'version': 'v1', 'clobTokenIds': []},
        {'version': 'v1', 'clobTokenIds': '{}'},
        {'active': 'true'},
    ],
)
def test_reject_market(api: Wire, change: Row) -> None:
    api.reply(RECORD | change)
    assert run(MARKET + 'get-instrument' + KEY, '') != 0


@pytest.mark.parametrize(
    'change',
    [
        {'market': '0x' + '34' * 32},
        {'asset_id': '42'},
        {'bids': [BID, BID]},
        {'asks': [ASK, {'price': '0.9', 'size': '5'}]},
        {'bids': [{'price': '1', 'size': '2'}, BID]},
        {'asks': [{'price': '0.8', 'size': '0'}, ASK]},
        {'timestamp': None},
    ],
)
def test_reject_book(api: Wire, change: Row) -> None:
    api.reply(RECORD, BOOK | change)
    assert run(MARKET + 'get-order-book' + KEY + OUTCOME + ' --limit 1', '') != 0


def test_scope(api: Wire) -> None:
    assert run(MARKET + 'get-instrument --symbol ../bad', '') != 0
    assert not api.calls
    api.reply(RECORD, {'id': '9'}, {'markets': [RECORD, RECORD]}, transport.Response(400, b'{}'))
    assert run(MARKET + 'get-ticker' + KEY + ' --outcome ' + LEGACY, '') != 0
    assert len(api.calls) == 1
    assert run(MARKET + 'get-event --event-id 8', '') != 0
    assert run(MARKET + 'get-instruments', '') != 0
    assert run(MARKET + 'get-instrument' + KEY, '') != 0
    assert len(api.calls) == 4


@pytest.mark.parametrize('value', [0, 12345.000006])
def test_priced_interest(api: Wire, capsys: pytest.CaptureFixture[str], value: float) -> None:
    api.reply(RECORD, {'data': [{'condition_id': CONDITION, 'value': value}]})
    assert run(MARKET + 'get-open-interest' + KEY, '') == 0
    result = json.loads(capsys.readouterr().out)
    assert result['available'] is True
    assert result['conditionId'] == CONDITION
    assert result['quantityUnit'] == 'USDC'
    assert result['basis'] == 'priced_gross'
    assert result['openInterest'] == str(value)
    assert api.params() == {'condition': [CONDITION]}
    assert api.calls[-1][1].startswith('https://data-api.polymarket.com/v2/oi?')


def test_absent_interest(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    api.reply(RECORD, {'data': []})
    assert run(MARKET + 'get-open-interest' + KEY, '') == 0
    result = json.loads(capsys.readouterr().out)
    assert result['available'] is False
    assert result['openInterest'] is None


@pytest.mark.parametrize(
    'items',
    [
        [{'condition_id': 'GLOBAL', 'value': 120}],
        [{'condition_id': '0x' + '13' * 32, 'value': 1}],
        [{'condition_id': CONDITION, 'value': 1}] * 2,
        *[[{'condition_id': CONDITION, 'value': v}] for v in ('120', None, True, -1)],
    ],
)
def test_unverified_interest(api: Wire, items: object) -> None:
    api.reply(RECORD, {'data': items})
    assert run(MARKET + 'get-open-interest' + KEY, '') == 1
