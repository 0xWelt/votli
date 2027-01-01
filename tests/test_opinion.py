"""Anonymous Opinion market discovery, native identifiers and settlement evidence."""

import asyncio
import json
from typing import TYPE_CHECKING

import pytest

from votli import create_exchange
from votli.core import transport

from tests.helpers import run
from tests.rest_helpers import Wire


if TYPE_CHECKING:
    from votli.core.values import Row


PREFIX = '--venue opinion --product prediction '
MARKET = PREFIX + 'market '
KEY = ' --symbol 23'
TOKEN = str(2**253 + 1)
OUTCOME = ' --outcome ' + TOKEN
CONDITION = 'cd' * 32
QUESTION = 'ef' * 32
QUOTE = '0x' + '12' * 20
RECORD: Row = {
    'marketId': 23,
    'marketType': 0,
    'marketTitle': 'Winter?',
    'status': 2,
    'statusEnum': 'Activated',
    'yesLabel': 'Cold',
    'noLabel': 'Warm',
    'yesTokenId': TOKEN,
    'noTokenId': '42',
    'conditionId': CONDITION,
    'questionId': QUESTION,
    'quoteToken': QUOTE,
    'chainId': '56',
    'rules': 'Winter in Celsius.',
    'cutoffAt': 0,
    'resolvedAt': 0,
    'resultTokenId': '',
}
EVENT: Row = {
    'marketId': 4,
    'status': 2,
    'statusEnum': 'Activated',
    'marketType': 1,
    'marketTitle': 'Climate',
    'childMarkets': [RECORD],
}
BID = {'price': '0.1', 'size': '1.000000000000000003'}
ASK = {'price': '0.4', 'size': '2'}
BOOK: Row = {
    'market': QUESTION,
    'tokenId': TOKEN,
    'timestamp': 1798766015000,
    'bids': [BID],
    'asks': [ASK, {'price': '0.5', 'size': '6.5'}],
}


def connect(monkeypatch: pytest.MonkeyPatch) -> Wire:
    return Wire(monkeypatch, 'opinion', 'openapi.opinion.trade')


@pytest.fixture
def api(monkeypatch: pytest.MonkeyPatch) -> Wire:
    return connect(monkeypatch)


def ok(data: Row) -> Row:
    return {'errno': 0, 'errmsg': '', 'result': data}


def detail(data: Row = RECORD) -> Row:
    return ok({'data': data})


def test_discovery(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    api.reply(
        ok({'list': [EVENT], 'total': 3}),
        detail(EVENT),
        ok(
            {
                'list': [RECORD | {'conditionId': ''}, RECORD | {'marketId': 25, 'noTokenId': ''}],
                'total': 2,
            }
        ),
    )
    assert run(MARKET + 'get-events --page 2 --limit 1 --label-id 9', '') == 0
    result = json.loads(capsys.readouterr().out)
    assert result['data'][0]['markets'] == ['23']
    assert result['nextPage'] == 3
    assert api.params() == {
        'marketType': ['1'],
        'page': ['2'],
        'limit': ['1'],
        'status': ['activated'],
        'labelId': ['9'],
        'sortBy': ['1'],
    }
    assert run(MARKET + 'get-event --event-id 4', '') == 0
    assert api.calls[-1][1].endswith('/market/categorical/4')
    assert json.loads(capsys.readouterr().out)['markets'][0]['symbol'] == '23'
    assert run(MARKET + 'get-instruments --state all', '') == 0
    result = json.loads(capsys.readouterr().out)
    assert result['nextPage'] is None
    assert result['data'][0]['outcomes'][0]['id'] == TOKEN
    assert 'warning' in result['data'][1]
    assert 'status' not in api.params()
    assert api.params()['marketType'] == ['0']
    assert all('apikey' not in h for _, _, h, _ in api.calls)


def test_exact_token(api: Wire) -> None:
    api.reply(detail())

    async def inspect() -> None:
        async with create_exchange('opinion', product='prediction') as venue:
            info = await venue.market.get_instrument('23')
            assert info.select(TOKEN).label == 'Cold'
            assert info.condition_id == CONDITION
            assert info.question_id == QUESTION
            assert info.chain_id == '56'

    asyncio.run(inspect())


def test_prices(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    api.reply(
        detail(),
        ok(BOOK),
        detail(),
        ok(
            {
                'tokenId': TOKEN,
                'timestamp': 1798766017000,
                'price': '0.20',
                'size': '3',
                'side': 'sell-limit',
            }
        ),
        detail(),
        ok({'history': [{'t': 530, 'p': '0.25'}, {'t': 500, 'p': '0.26'}]}),
    )
    assert run(MARKET + 'get-order-book' + KEY + OUTCOME + ' --limit 1', '') == 0
    data = json.loads(capsys.readouterr().out)
    assert data['bids'][0]['quantity'] == BID['size']
    assert data['asks'] == [{'price': '0.4', 'quantity': '2'}]
    assert api.params() == {'token_id': [TOKEN]}
    assert run(MARKET + 'get-ticker' + KEY + OUTCOME, '') == 0
    data = json.loads(capsys.readouterr().out)
    assert data['last'] == '0.20'
    assert data['side'] == 'sell-limit'
    assert (
        run(
            MARKET
            + 'get-price-history'
            + KEY
            + OUTCOME
            + ' --interval 1m --start-at 480 --end-at 600',
            '',
        )
        == 0
    )
    data = json.loads(capsys.readouterr().out)
    assert data['timestampUnit'] == 's'
    assert data['history'][0] == {'p': '0.25', 't': 530}
    assert api.params() == {
        'token_id': [TOKEN],
        'interval': ['1m'],
        'start_at': ['480'],
        'end_at': ['600'],
    }


def test_resolution(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    dispute = {'phase': 'disputed', 'proposedTokenId': TOKEN, 'disputeDeadline': 1798766080}
    resolved = RECORD | {
        'status': 4,
        'statusEnum': 'Resolved',
        'resultTokenId': '42',
        'resolvedAt': 1798766090,
    }
    api.reply(
        detail(RECORD | {'resolution': dispute}),
        detail(resolved | {'resolution': dispute | {'phase': 'finalized'}}),
        detail(resolved | {'resultTokenId': ''}),
    )
    for expected in [False, True, False]:
        assert run(MARKET + 'get-resolution' + KEY, '') == 0
        data = json.loads(capsys.readouterr().out)
        assert data['resolved'] is expected
        if expected:
            assert data['result_token_id'] == '42'
            assert data['resolution']['proposed_token_id'] == TOKEN


@pytest.mark.parametrize(
    'diff',
    [
        {'marketId': 24},
        {'marketType': 1},
        {'marketType': False},
        {'yesTokenId': '42'},
        {'yesTokenId': str(2**256)},
        {'noLabel': 'Cold'},
        {'quoteToken': 'x'},
        {'chainId': -1},
        {'statusEnum': 'Resolved'},
        {'resultTokenId': '1'},
        {'conditionId': ''},
        {'questionId': 'z' * 64},
        {'resolution': {'phase': 'proposed', 'proposedTokenId': '52'}},
    ],
)
def test_bad_mapping(api: Wire, diff: Row) -> None:
    api.reply(detail(RECORD | diff))
    assert run(MARKET + 'get-instrument' + KEY, '') != 0


@pytest.mark.parametrize(
    'diff',
    [
        {'market': CONDITION},
        {'tokenId': '42'},
        {'timestamp': None},
        {'bids': [BID, BID]},
        {'asks': [ASK, BID]},
        {'asks': [ASK | {'price': '1.1'}]},
    ],
)
def test_bad_book(api: Wire, diff: Row) -> None:
    api.reply(detail(), ok(BOOK | diff))
    assert run(MARKET + 'get-order-book' + KEY + OUTCOME + ' --limit 1', '') != 0


def test_errors(api: Wire) -> None:
    assert run(MARKET + 'get-instrument --symbol ../bad', '') != 0
    assert run(MARKET + 'get-price-history' + KEY + OUTCOME + ' --start-at 60 --end-at 30', '') != 0
    assert not api.calls
    api.reply(
        detail(),
        ok({'list': [RECORD, RECORD], 'total': 2}),
        detail(EVENT),
        detail() | {'errno': False},
        detail() | {'errno': 11020},
        transport.Response(403, b'{}'),
    )
    assert run(MARKET + 'get-ticker' + KEY + ' --outcome 99', '') != 0
    assert len(api.calls) == 1
    assert run(MARKET + 'get-instruments', '') != 0
    assert run(MARKET + 'get-event --event-id 5', '') != 0
    for _ in range(3):
        assert run(MARKET + 'get-instrument' + KEY, '') != 0
    assert not api.queue


def test_native_buckets(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    samples: Row = {'history': [{'t': 600, 'p': '0.1'}]}
    api.reply(detail(), ok(samples), detail(), ok(samples | {'tokenId': '42'}))
    cmd = MARKET + 'get-price-history' + KEY + OUTCOME + ' --start-at 612'
    assert run(cmd, '') == 0
    data = json.loads(capsys.readouterr().out)
    assert data['history'] == samples['history']
    assert 'warning' in data
    assert run(cmd, '') != 0
