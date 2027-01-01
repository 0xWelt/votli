"""Synthetic Aster V3 instruments. Symbols may be shared, origins and filters cannot be."""

import asyncio
import json
from decimal import Decimal
from typing import TYPE_CHECKING

import pytest

from votli import create_exchange

from tests.helpers import run
from tests.rest_helpers import Wire


if TYPE_CHECKING:
    from votli.core.values import Row
    from votli.exchanges.aster import market


PERP = '--venue aster '
CASH = '--venue aster --product spot '
SYMBOL = 'BTCUSDT'
ASSET = ' --symbol ' + SYMBOL
TIME = 1777777777777


def prefix(cash: bool) -> str:
    return CASH if cash else PERP


def endpoint(cash: bool) -> str:
    return 'https://sapi.asterdex.com/api/v3/' if cash else 'https://fapi.asterdex.com/fapi/v3/'


def product(*, cash: bool = False) -> Row:
    filters: list[Row] = [
        {
            'filterType': 'PRICE_FILTER',
            'minPrice': '0.01',
            'maxPrice': '1000000',
            'tickSize': '0.01' if cash else '0.1',
        },
        {
            'filterType': 'LOT_SIZE',
            'minQty': '0.00001' if cash else '0.001',
            'maxQty': '100',
            'stepSize': '0.00001' if cash else '0.001',
        },
        {'filterType': 'MARKET_LOT_SIZE', 'minQty': '0.001', 'maxQty': '10', 'stepSize': '0.001'},
    ]
    result: Row = {
        'symbol': SYMBOL,
        'baseAsset': 'BTC',
        'quoteAsset': 'USDT',
        'status': 'TRADING',
        'filters': filters,
        'orderTypes': ['LIMIT', 'MARKET'],
        'timeInForce': ['GTC', 'IOC', 'GTX', 'HIDDEN'],
    }
    if cash:
        filters.extend(
            [
                {'filterType': 'MIN_NOTIONAL', 'minNotional': '10'},
                {'filterType': 'NOTIONAL', 'minNotional': '10'},
            ]
        )
    else:
        filters.append({'filterType': 'MIN_NOTIONAL', 'notional': '5'})
        result.update(contractType='PERPETUAL', marginAsset='USDT')
    return result


def catalog(*, cash: bool = False) -> Row:
    return {'symbols': [product(cash=cash)]}


def connect(monkeypatch: pytest.MonkeyPatch, *, cash: bool) -> Wire:
    return Wire(monkeypatch, 'aster', 'sapi.asterdex.com' if cash else 'fapi.asterdex.com')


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
    assert json.loads(capsys.readouterr().out)['data'] == [spec.model_dump(mode='json')]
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
