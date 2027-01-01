"""Synthetic Aster V3 instruments. Symbols may be shared, origins and filters cannot be."""

import asyncio
import json
from decimal import Decimal
from typing import TYPE_CHECKING

import pytest

from votli import create_exchange

from tests.fixtures.aster import (
    ASSET,
    CASH,
    PERP,
    SYMBOL,
    TIME,
    catalog,
    connect,
    endpoint,
    prefix,
    product,
)
from tests.helpers import run


if TYPE_CHECKING:
    from votli.core.values import Row
    from votli.exchanges.aster import market


@pytest.mark.parametrize('cash', [True, False])
def test_product(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], *, cash: bool
) -> None:
    api = connect(monkeypatch, cash=cash)
    data = {
        'symbols': [
            product(cash=cash),
            product(cash=not cash),
            product() | {'marginAsset': 'USDC'},
            product() | {'status': 'SETTLING'},
        ]
    }
    api.reply(data, data)

    async def get() -> market.Instrument:
        async with create_exchange(
            'aster', product='spot' if cash else 'usdt_perpetual'
        ) as exchange:
            return await exchange.market.get_instrument(SYMBOL)

    spec = asyncio.run(get())
    assert spec.price_tick == Decimal('0.01' if cash else '0.1')
    assert spec.step == Decimal('0.00001' if cash else '0.001')
    assert spec.max_notional is None
    assert run(prefix(cash) + 'market get-instruments --base BTC', '') == 0
    result = json.loads(capsys.readouterr().out)
    assert result['data'] == [spec.model_dump(mode='json')]
    assert result['catalogScope'] == 'snapshot'
    assert result['sourceCount'] == 4
    assert result['count'] == 1
    assert result['exclusionReasons'] == {'product': 2, 'unavailable': 1}
    assert {call[1] for call in api.calls} == {endpoint(cash) + 'exchangeInfo'}


@pytest.mark.parametrize('cash', [True, False])
def test_prices(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], *, cash: bool
) -> None:
    api = connect(monkeypatch, cash=cash)
    for operation, route, data in [
        ('get-ticker', 'ticker/24hr', {'symbol': SYMBOL, 'lastPrice': '100', 'closeTime': TIME}),
        (
            'get-order-book',
            'depth',
            {'T': TIME, 'lastUpdateId': 123, 'bids': [['50', '2']], 'asks': [['51', '1']]},
        ),
        (
            'get-recent-trades',
            'trades',
            [{'id': 56, 'price': '10', 'qty': '2', 'isBuyerMaker': True, 'time': TIME}],
        ),
        ('get-candles', 'klines', [[TIME, '1', '3', '1', '2', '3', TIME + 200, '4']]),
    ]:
        api.reply(catalog(cash=cash), data)
        assert run(prefix(cash) + 'market ' + operation + ASSET, '') == 0
        result = json.loads(capsys.readouterr().out)
        assert result['instId'] == SYMBOL
        assert result['quantityUnit'] == 'base'
        assert api.calls[-1][1].split('?')[0] == endpoint(cash) + route
        assert api.params()['symbol'] == [SYMBOL]
    assert all(
        method == 'GET' and headers == {'Accept': 'application/json'} and not body
        for method, _, headers, body in api.calls
    )


@pytest.mark.parametrize(
    'operation',
    ['get-funding-rate', 'get-index-price', 'get-mark-price', 'get-funding-rate-history'],
)
def test_derivatives(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], operation: str
) -> None:
    api = connect(monkeypatch, cash=False)
    assert run(CASH + 'market ' + operation + ASSET, '') == 3
    capsys.readouterr()
    assert not api.calls
    item = {
        'symbol': SYMBOL,
        'lastFundingRate': '-0.001',
        'indexPrice': '2',
        'markPrice': '3',
        'time': TIME,
        'nextFundingTime': TIME,
    }
    api.reply(
        catalog(),
        item
        if not operation.endswith('history')
        else [{'symbol': SYMBOL, 'fundingRate': '0.001', 'fundingTime': TIME}],
    )
    assert run(PERP + 'market ' + operation + ASSET, '') == 0
    result = json.loads(capsys.readouterr().out)['data'][0]
    if 'price' in operation:
        assert result['price'] == ('3' if 'mark' in operation else '2')
    else:
        assert result['rate'] == ('0.001' if 'history' in operation else '-0.001')


@pytest.mark.parametrize(
    'update',
    [
        {'symbol': 'ETHUSDT'},
        {'filters': []},
        {'contractType': 'FUTURES'},
        {'marginAsset': 'USDC'},
        {'filters': [{'filterType': 'PRICE_FILTER'}] * 2},
    ],
)
def test_bad_contract(monkeypatch: pytest.MonkeyPatch, update: Row) -> None:
    api = connect(monkeypatch, cash=False)
    api.reply({'symbols': [product() | update]})
    assert run(PERP + 'market get-ticker' + ASSET, '') == 1
    assert len(api.calls) == 1


def test_duplicate_or_swapped(monkeypatch: pytest.MonkeyPatch) -> None:
    api = connect(monkeypatch, cash=False)
    api.reply(
        {'symbols': [product(), product()]},
        catalog(),
        {'symbol': 'ETHUSDT', 'lastPrice': '10', 'closeTime': TIME},
        catalog(),
    )
    assert run(PERP + 'market get-instrument' + ASSET, '') == 1
    assert run(PERP + 'market get-ticker' + ASSET, '') == 1
    assert run(PERP + 'market get-order-book --limit 13' + ASSET, '') == 1
    assert len(api.calls) == 4


@pytest.mark.parametrize('cash', [True, False])
def test_calendar_candles(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], *, cash: bool
) -> None:
    api = connect(monkeypatch, cash=cash)
    # Leap year, UTC month boundaries.
    jan, feb, mar, apr = 1704067200000, 1706745600000, 1709251200000, 1711929600000
    cmd = (
        prefix(cash)
        + 'market get-candles'
        + ASSET
        + f' --interval 1M --start-time {jan} --end-time {apr} --limit 2'
    )
    first = [jan, '1', '3', '1', '2', '3', feb - 1, '4']
    second = [feb, '1', '3', '1', '2', '3', mar - 1, '4']
    api.reply(catalog(cash=cash), [first, second])
    assert run(cmd, '') == 0
    result = json.loads(capsys.readouterr().out)
    assert result['missingIntervals'] == 0
    assert result['remainingWindows'] == [{'startMs': mar, 'endMs': apr}]
    assert api.params()['startTime'] == [str(jan)]
    assert api.params()['endTime'] == [str(apr - 1)]
    api.reply(catalog(cash=cash), [first, [mar, *second[1:6], apr - 1, '4']])
    assert run(cmd, '') == 0
    assert json.loads(capsys.readouterr().out)['missingIntervals'] == 1
    api.reply(catalog(cash=cash), [[jan + 1, *first[1:]]])
    assert run(cmd, '') == 1


def test_aster_funding_window(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    api = connect(monkeypatch, cash=False)
    api.reply(
        catalog(cash=False), [{'symbol': SYMBOL, 'fundingRate': '0.00022', 'fundingTime': TIME + 1}]
    )
    cmd = (
        PERP
        + 'market get-funding-rate-history'
        + ASSET
        + f' --limit 1 --start-time {TIME} --end-time {TIME + 20}'
    )
    assert run(cmd, '') == 0
    assert api.params()['startTime'] == [str(TIME)]
    assert api.params()['endTime'] == [str(TIME + 19)]
    result = json.loads(capsys.readouterr().out)
    assert result['remainingWindows'] == [{'startMs': TIME + 2, 'endMs': TIME + 20}]


def test_usdc_public_market(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    api = connect(monkeypatch, cash=False)
    quote = 'BTCUSDC'
    valid = product() | {'quoteAsset': 'USDC', 'marginAsset': 'USDC', 'symbol': quote}
    listing = {
        'symbols': [
            valid,
            product(),
            product(cash=True),
            valid | {'contractType': 'FUTURES'},
            valid | {'marginAsset': 'USDT'},
            valid | {'quoteAsset': 'USDT'},
            valid | {'status': 'SETTLING'},
        ]
    }
    api.reply(
        listing,
        listing,
        listing,
        {'symbol': quote, 'markPrice': '21', 'time': TIME},
        listing,
        listing,
    )

    async def get() -> market.Instrument:
        async with create_exchange('aster', product='usdc_perpetual') as exchange:
            return await exchange.market.get_instrument(quote)

    spec = asyncio.run(get())
    assert spec.product == 'usdc_perpetual'
    assert spec.settle == spec.quote == 'USDC'
    assert spec.base == 'BTC'
    assert spec.quantity_unit == 'base'
    prefix_usdc = PERP + '--product usdc_perpetual '
    assert run(prefix_usdc + 'market get-instruments', '') == 0
    page = json.loads(capsys.readouterr().out)
    assert page['data'] == [spec.model_dump(mode='json')]
    assert page['exclusionReasons'] == {'product': 5, 'unavailable': 1}
    assert run(prefix_usdc + 'market get-mark-price --symbol BTCUSDC', '') == 0
    assert json.loads(capsys.readouterr().out)['data'][0]['price'] == '21'
    assert api.params()['symbol'] == [quote]
    assert run(prefix_usdc + 'market get-ticker' + ASSET, '') == 1
    assert run(PERP + 'market get-instrument --symbol BTCUSDC', '') == 1
    assert len(api.calls) == 6
    assert all(
        method == 'GET'
        and url.startswith(endpoint(False))
        and headers == {'Accept': 'application/json'}
        and not body
        for method, url, headers, body in api.calls
    )


def test_usdc_has_no_signed_operations(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    api = connect(monkeypatch, cash=False)
    selected = PERP + '--product usdc_perpetual '
    assert run(selected + 'capabilities', '') == 0
    info = json.loads(capsys.readouterr().out)['venues']['aster']
    assert 'signature' not in info
    assert 'positionSideRequired' not in info
    assert run(selected + 'account get-positions', '') == 3
    assert run(selected + 'trade place-order') == 3
    assert not api.calls
