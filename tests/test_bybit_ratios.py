"""Only native, publicly documented Bybit holder populations."""

import json

import pytest

from tests.fixtures import bybit as by
from tests.fixtures import delivery, inverse
from tests.fixtures.public import public
from tests.helpers import run
from tests.rest_helpers import Wire


CMD = 'market get-long-short-ratio --symbol '
ROW = {'symbol': by.SYMBOL, 'timestamp': '1798810800000', 'buyRatio': '0.48', 'sellRatio': '0.52'}


@pytest.mark.parametrize(
    ('prod', 'symbol', 'spec', 'category'),
    [
        ('usdt_perpetual', by.SYMBOL, by.page(by.PRODUCT), 'linear'),
        ('coin_perpetual', 'BTCUSD', inverse.SPEC['bybit'], 'inverse'),
        (
            'usdt_futures',
            delivery.BYBIT_USDT,
            by.page(delivery.DATA[delivery.BYBIT_USDT]),
            'linear',
        ),
        (
            'coin_futures',
            delivery.BYBIT_COIN,
            inverse.inverse(delivery.DATA[delivery.BYBIT_COIN]),
            'inverse',
        ),
    ],
)
def test_holder_denominator(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    prod: str,
    symbol: str,
    spec: object,
    category: str,
) -> None:
    api = Wire(monkeypatch, 'bybit', 'api.bybit.com')
    api.reply(spec, by.reply({'list': [ROW | {'symbol': symbol}], 'nextPageCursor': 'more'}))
    assert run(by.PREFIX + '--product ' + prod + ' ' + CMD + symbol, '') == 0
    assert api.params() == {
        'category': [category],
        'symbol': [symbol],
        'period': ['5min'],
        'limit': ['20'],
    }
    assert '/v5/market/account-ratio?' in api.calls[-1][1]
    assert 'X-BAPI-SIGN' not in api.calls[-1][2]
    out = json.loads(capsys.readouterr().out)
    assert out['data'] == [{'timestamp': 1798810800000, 'longShare': '0.48', 'shortShare': '0.52'}]
    assert out['hasMore']
    assert out['cohort'] == 'all_holders'
    assert out['shareDenominator'] == 'cohort_accounts'
    assert 'ratioDenominator' not in out


@pytest.mark.parametrize(
    'values',
    [
        [ROW, ROW],
        [ROW | {'symbol': 'OTHER'}],
        [ROW | {'buyRatio': '1.04'}],
        [ROW | {'sellRatio': None}],
    ],
)
def test_wrong_sample(monkeypatch: pytest.MonkeyPatch, values: list[object]) -> None:
    api = public(monkeypatch, 'bybit')
    api.reply(by.reply({'list': values}))
    assert run(by.PREFIX + CMD + by.SYMBOL, '') == 1


def test_no_usdc_or_top_series(monkeypatch: pytest.MonkeyPatch) -> None:
    api = public(monkeypatch, 'bybit')
    assert run(by.PREFIX + '--product usdc_perpetual ' + CMD + 'BTCPERP', '') == 3
    assert run(by.PREFIX + CMD + by.SYMBOL + ' --sample top-accounts', '') == 3
    assert not api.calls
