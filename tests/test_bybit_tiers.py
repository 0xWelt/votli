"""Native risk IDs are independent of leverage and order units."""

import json

import pytest

from tests.fixtures import bybit as by
from tests.fixtures import delivery, inverse
from tests.fixtures.public import public
from tests.helpers import run
from tests.rest_helpers import Wire


ACTION = 'market get-position-tiers --symbol '
FIRST: dict[str, object] = {
    'id': 10001,
    'symbol': by.SYMBOL,
    'isLowestRisk': 1,
    'riskLimitValue': '100000',
    'initialMargin': '0.008',
    'maintenanceMargin': 0.004,
    'maxLeverage': '125.00',
    'mmDeduction': '',
}
NEXT = FIRST | {'id': 10002, 'isLowestRisk': 0, 'riskLimitValue': '200000', 'mmDeduction': '120'}


def test_risk_cursor(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    api = public(monkeypatch, 'bybit')
    api.reply(by.page(FIRST, cursor='new%2F1'), by.page(NEXT))
    assert run(by.PREFIX + ACTION + by.SYMBOL, '') == 0
    args = {'category': ['linear'], 'symbol': [by.SYMBOL]}
    assert api.params(1) == args
    assert api.params(2) == args | {'cursor': ['new/1']}
    assert all('/v5/market/risk-limit?' in c[1] and c[0] == 'GET' for c in api.calls[1:])
    result = json.loads(capsys.readouterr().out)
    assert result['tierUnit'] == 'USDT'
    assert result['quantityUnit'] == 'base'
    first, second = result['data']
    assert first['maintenanceMargin'] == '0.004'
    assert first['id'] == 10001
    assert 'mmDeduction' not in first
    assert second['mmDeduction'] == '120'


@pytest.mark.parametrize(
    ('symbol', 'prod', 'category', 'unit', 'spec'),
    [
        (
            'BTCPERP',
            'usdc_perpetual',
            'linear',
            'USDC',
            by.page(by.PRODUCT | {'symbol': 'BTCPERP', 'quoteCoin': 'USDC', 'settleCoin': 'USDC'}),
        ),
        ('BTCUSD', 'coin_perpetual', 'inverse', 'BTC', inverse.SPEC['bybit']),
        (
            delivery.BYBIT_COIN,
            'coin_futures',
            'inverse',
            'BTC',
            inverse.inverse(delivery.DATA[delivery.BYBIT_COIN]),
        ),
        (
            delivery.BYBIT_USDT,
            'usdt_futures',
            'linear',
            'USDT',
            by.page(delivery.DATA[delivery.BYBIT_USDT]),
        ),
    ],
)
def test_tier_context(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    symbol: str,
    prod: str,
    category: str,
    unit: str,
    spec: object,
) -> None:
    api = Wire(monkeypatch, 'bybit', 'api.bybit.com')
    api.reply(
        spec,
        by.reply(
            {'category': category, 'list': [FIRST | {'symbol': symbol}], 'nextPageCursor': ''}
        ),
    )
    assert run(by.PREFIX + '--product ' + prod + ' ' + ACTION + symbol, '') == 0
    assert api.params() == {'category': [category], 'symbol': [symbol]}
    out = json.loads(capsys.readouterr().out)
    assert out['tierUnit'] == unit
    assert out['instId'] == symbol
    assert out['quantityUnit'] == ('contract' if category == 'inverse' else 'base')


@pytest.mark.parametrize(
    'patch',
    [
        {'symbol': 'OTHER'},
        {'isLowestRisk': True},
        {'id': 10001},
        {'riskLimitValue': '99999'},
        {'initialMargin': None},
        {'maxLeverage': '0'},
        {'mmDeduction': '-2'},
    ],
)
def test_wrong_tier(monkeypatch: pytest.MonkeyPatch, patch: dict[str, object]) -> None:
    api = public(monkeypatch, 'bybit')
    api.reply(by.page(FIRST, NEXT | patch))
    assert run(by.PREFIX + ACTION + by.SYMBOL, '') == 1


@pytest.mark.parametrize(
    'pages',
    [
        [by.page()],
        [inverse.inverse(FIRST)],
        [by.page(FIRST, cursor='a'), by.page(NEXT, cursor='a')],
    ],
)
def test_invalid_tier_pages(monkeypatch: pytest.MonkeyPatch, pages: list[object]) -> None:
    api = public(monkeypatch, 'bybit')
    api.reply(*pages)
    assert run(by.PREFIX + ACTION + by.SYMBOL, '') == 1


def test_no_tier_mode(monkeypatch: pytest.MonkeyPatch) -> None:
    api = public(monkeypatch, 'bybit')
    assert run(by.PREFIX + ACTION + by.SYMBOL + ' --margin-mode isolated', '') == 3
    assert not api.calls
