"""Pin a slot's identity and raw YES book across short market rollovers."""

import asyncio
import json
from typing import TYPE_CHECKING

import pytest

from votli import create_exchange
from votli.core import transport

from tests.fixtures.limitless import (
    AMM,
    DATA,
    EXPIRY,
    FEE,
    KEY,
    NO,
    PREFIX,
    SERIES,
    SLOT,
    SYMBOL,
    TIMELINE,
    YES,
    connect,
)
from tests.helpers import run


if TYPE_CHECKING:
    from votli.core.values import Row

    from tests.rest_helpers import Wire


MARKET = PREFIX + 'market '
GROUP = {'slug': 'group', 'marketType': 'group', 'title': 'Example group', 'markets': [DATA]}
BID = {'side': 'BUY', 'price': 0.437, 'size': 2500000}
ASK = {'side': 'SELL', 'price': 0.44, 'size': 12345}
BOOK = {'tokenId': YES, 'bids': [BID], 'asks': [ASK], 'lastTradePrice': None, 'minSize': '50000000'}


@pytest.fixture
def api(monkeypatch: pytest.MonkeyPatch) -> Wire:
    return connect(monkeypatch)


def test_group_and_single(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    api.reply(
        {'data': [GROUP], 'totalMarketsCount': 2},
        GROUP,
        {'data': [DATA], 'totalMarketsCount': 1},
        DATA,
    )
    assert run(MARKET + 'get-events --limit 1', '') == 0
    assert api.params() == {'page': ['1'], 'limit': ['1'], 'tradeType': ['group']}
    assert json.loads(capsys.readouterr().out)['nextPage'] == 2
    assert run(MARKET + 'get-event --event-id group', '') == 0
    assert json.loads(capsys.readouterr().out)['markets'][0]['slug'] == SYMBOL
    assert run(MARKET + 'get-instruments', '') == 0
    page = json.loads(capsys.readouterr().out)
    assert page['firstPage']
    assert not page['hasNextPage']
    assert page['count'] == 1
    assert not page['possiblyTruncated']
    result = page['data'][0]
    assert result['symbol'] == SYMBOL
    assert result['outcomes'][0]['id'] == YES
    assert result['price_unit'] == 'probability'
    assert result['fee_module'] == FEE

    async def check() -> None:
        async with create_exchange('limitless', product='prediction') as exchange:
            spec = await exchange.market.get_instrument(SYMBOL)
            assert spec.series == SERIES
            assert spec.expires_at == EXPIRY
            assert spec.select(NO).price == '0.563'

    asyncio.run(check())


def test_exact_slot(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    api.reply(
        DATA,
        TIMELINE,
        DATA | {'slug': 'different'},
        TIMELINE | {'anchor': {'slug': 'next'}},
        TIMELINE | {'batch': [SLOT, SLOT]},
    )
    assert run(MARKET + 'resolve-series --series ' + SERIES, '') == 0
    assert api.calls[0][1].endswith('/markets/stable/' + SERIES)
    assert json.loads(capsys.readouterr().out)['instance'] == SYMBOL
    assert run(MARKET + 'get-timeline' + KEY, '') == 0
    assert json.loads(capsys.readouterr().out)['current']['tradable']
    assert run(MARKET + 'get-instrument' + KEY, '') != 0
    assert run(MARKET + 'get-timeline' + KEY, '') != 0
    assert run(MARKET + 'get-timeline' + KEY, '') != 0


def test_book(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    api.reply(DATA, BOOK, AMM, AMM)
    assert run(MARKET + 'get-order-book' + KEY, '') == 0
    result = json.loads(capsys.readouterr().out)
    assert result['bids'] == [{'price': '0.437', 'quantity': '2500000'}]
    assert result['quantityUnit'] == 'raw'
    assert result['quantityDecimals'] == 6
    assert result['outcome'] == YES
    assert result['priceBasis'] == 'YES'
    assert run(MARKET + 'get-ticker' + KEY, '') == 0
    amm = json.loads(capsys.readouterr().out)
    assert amm['priceUnit'] == 'percent'
    assert amm['outcomes'][1]['price'] == '57'
    assert run(MARKET + 'get-order-book' + KEY, '') == 3
    assert len(api.calls) == 4


def test_split(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    closed = DATA | {'expired': True, 'status': 'RESOLVED'}
    api.reply(
        DATA | {'expired': True},
        closed | {'winningOutcomeIndex': None, 'payoutNumerators': [70, 30]},
        closed | {'winningOutcomeIndex': 1, 'payoutNumerators': [0, 1]},
        closed,
        closed | {'winningOutcomeIndex': 1, 'payoutNumerators': [1, 0]},
    )
    cmd = MARKET + 'get-resolution' + KEY
    assert run(cmd, '') == 0
    assert not json.loads(capsys.readouterr().out)['resolved']
    assert run(cmd, '') == 0
    result = json.loads(capsys.readouterr().out)
    assert result['split']
    assert result['payoutNumerators'] == ['70', '30']
    assert run(cmd, '') == 0
    assert json.loads(capsys.readouterr().out)['winner'] == NO
    assert run(cmd, '') != 0
    assert run(cmd, '') != 0


@pytest.mark.parametrize(
    'change',
    [
        {'bids': [BID, BID]},
        {'bids': [ASK]},
        {'tokenId': NO},
        {'asks': [ASK | {'size': 1.5}]},
        {'asks': [ASK | {'price': 1.1}]},
    ],
)
def test_bad_book(api: Wire, change: Row) -> None:
    api.reply(DATA, BOOK | change)
    assert run(MARKET + 'get-order-book' + KEY, '') != 0


@pytest.mark.parametrize(
    'change',
    [
        {'tokens': {'yes': YES, 'no': YES}},
        {'tokens': {'yes': 1, 'no': NO}},
        {'expirationTimestamp': 300},
        {'marketType': 'group'},
        {'prices': [4, 5]},
        {'tradeType': 'unknown'},
        {'conditionId': 'bad'},
    ],
)
def test_malformed(api: Wire, change: Row) -> None:
    api.reply(DATA | change)
    assert run(MARKET + 'get-instrument' + KEY, '') != 0


def test_filters(api: Wire) -> None:
    assert run(MARKET + 'get-instrument --symbol ../orders', '') != 0
    assert not api.calls
    api.reply({'data': [AMM], 'totalMarketsCount': 1}, transport.Response(500, b'{}'))
    assert run(MARKET + 'get-instruments', '') != 0
    assert run(MARKET + 'get-instruments', '') != 0
    assert len(api.calls) == 2
