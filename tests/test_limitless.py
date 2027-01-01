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
    END,
    EXPIRY,
    FEE,
    KEY,
    NO,
    PREFIX,
    SERIES,
    SLOT,
    START,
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


HISTORY = MARKET + 'get-price-history' + KEY
PRICES = {
    'marketStatus': 'FUNDED',
    'title': DATA['title'],
    'prices': [{'timestamp': str(EXPIRY - 1000), 'price': 0.61}],
}


def test_lookback_and_terminal(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    points = [{'timestamp': str(EXPIRY - i * 1000), 'price': 0.625} for i in range(97)]
    api.reply(DATA, PRICES | {'prices': points})
    assert run(HISTORY, '') == 0
    result = json.loads(capsys.readouterr().out)
    assert result['lookbackSeconds'] == 86400
    assert result['timestampUnit'] == 'ms'
    assert result['outcome'] == YES
    assert result['history'][0] == {'p': '0.625', 't': EXPIRY}
    assert result['count'] == 97
    assert api.params() == {'interval': ['1d']}
    assert '/markets/' + SYMBOL + '/historical-price?' in api.calls[1][1]


def test_month_lookback(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    api.reply(DATA, PRICES | {'prices': []})
    assert run(HISTORY + ' --interval 1m', '') == 0
    result = json.loads(capsys.readouterr().out)
    assert result['lookbackSeconds'] == 30 * 86400
    assert not result['history']
    assert api.params() == {'interval': ['1m']}


def test_native_amm_history(api: Wire) -> None:
    api.reply(AMM, PRICES)

    async def read() -> None:
        async with create_exchange('limitless', product='prediction') as venue:
            result = await venue.market.get_price_history(symbol=SYMBOL, interval='all')
            assert result.final['outcome'] == 'yes'
            assert result.final['priceUnit'] == 'probability'
            assert result.final['lookbackSeconds'] is None
            assert '0.5' in str(result.final['warning'])

    asyncio.run(read())


def test_payout_point(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    api.reply(
        DATA | {'status': 'RESOLVED'},
        PRICES
        | {'marketStatus': 'RESOLVED', 'prices': [{'timestamp': str(EXPIRY + 1000), 'price': 0}]},
    )
    assert run(HISTORY, '') == 0
    result = json.loads(capsys.readouterr().out)
    assert 'payout' in result['warning']
    assert result['history'][0]['p'] == '0'


@pytest.mark.parametrize(
    'data',
    [
        [PRICES],
        PRICES | {'title': 'other'},
        PRICES | {'marketStatus': 'LOCKED'},
        PRICES | {'prices': PRICES['prices'] * 2},
        *[
            PRICES | {'prices': [{'timestamp': str(EXPIRY), 'price': 0.5} | change]}
            for change in (
                {'price': 1.1},
                {'price': False},
                {'price': '0.61'},
                {'timestamp': EXPIRY},
                {'timestamp': '12'},
            )
        ],
    ],
)
def test_wrong_price_series(api: Wire, data: object) -> None:
    api.reply(DATA, data)
    assert run(HISTORY, '') == 1


def test_series_alias_does_not_select_another_history(api: Wire) -> None:
    api.reply(DATA | {'slug': SERIES})
    assert run(HISTORY, '') == 1
    assert len(api.calls) == 1


TRADES = MARKET + 'get-recent-trades' + KEY
EVENT = {
    'createdAt': START,
    'price': 0.42,
    'tokenId': YES,
    'side': 0,
    'makerAmount': '1050000',
    'takerAmount': '1050000',
    'matchedSize': '2500000',
    'txHash': '0x' + '99' * 32,
    'profile': {'username': 'omit'},
}
PAGE = {'limit': 100, 'page': 1, 'totalRows': 1, 'totalPages': 1, 'events': [EVENT]}


def test_public_events(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    api.reply(
        DATA,
        PAGE
        | {
            'events': [
                EVENT | {'side': 1, 'tokenId': NO, 'createdAt': '2032-01-01T00:00:00.123Z'},
                EVENT,
            ],
            'limit': 2,
            'totalRows': 3,
            'totalPages': 2,
        },
    )
    assert run(TRADES + ' --limit 2', '') == 0
    result = json.loads(capsys.readouterr().out)
    assert result['nextPage'] == 2
    assert result['tradeStatus'] == 'MINED'
    assert result['amountDecimals'] == 6
    assert result['quantityUnit'] == 'raw'
    assert 'omit' not in str(result)
    sell, buy = result['data']
    assert sell['tradeId'] is None
    assert sell['txHash'] == buy['txHash']
    assert sell['timestamp'] - buy['timestamp'] == 123
    assert (sell['takerSide'], sell['label']) == ('sell', 'NO')
    assert (buy['takerSide'], buy['outcome']) == ('buy', YES)
    assert buy['quantity'] == '2500000'
    assert buy['collateralCostRaw'] == '1050000'
    assert '/markets/' + SYMBOL + '/events?' in api.calls[1][1]
    assert api.params() == {'limit': ['2'], 'page': ['1']}


def test_events_out_of_range(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    api.reply(DATA, {'events': [], 'totalPages': 0})
    assert run(TRADES + ' --page 3', '') == 0
    data = json.loads(capsys.readouterr().out)
    assert data['totalRows'] is None
    assert data['nextPage'] is None
    assert data['data'] == []


def test_no_amm_events(api: Wire) -> None:
    with pytest.raises(SystemExit):
        run(TRADES + ' --limit 101', '')
    assert not api.calls
    api.reply(AMM)
    assert run(TRADES, '') == 3
    assert len(api.calls) == 1


@pytest.mark.parametrize(
    'changes',
    [
        {'page': 2},
        {'limit': 99},
        {'totalRows': 101},
        {'totalPages': False},
        {'events': [EVENT, EVENT | {'createdAt': END}], 'totalRows': 2},
        *[
            {'events': [EVENT | item]}
            for item in (
                {'matchedSize': '0'},
                {'tokenId': '123'},
                {'makerAmount': '3'},
                {'status': 'PENDING'},
                {'side': False},
                {'price': 2},
                {'txHash': 'bad'},
                {'createdAt': START[:-1]},
            )
        ],
    ],
)
def test_invalid_match(api: Wire, changes: Row) -> None:
    api.reply(DATA, PAGE | changes)
    assert run(TRADES, '') == 1
