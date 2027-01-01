"""Public derivative ratios must stay on the selected symbol or rolling COIN-M series."""

import json

import pytest

from tests.fixtures import delivery, inverse
from tests.fixtures.binance import product
from tests.fixtures.public import public
from tests.helpers import run
from tests.rest_helpers import Wire


CMD = '--venue binance --product '
ACTION = ' market get-long-short-ratio --symbol '
BASE = {'timestamp': 1798810800000, 'longShortRatio': '0.2449'}
ACCOUNT = {'longAccount': '0.1960', 'shortAccount': '0.8002'}
POSITION = {'longPosition': '0.1960', 'shortPosition': '0.8002'}


@pytest.mark.parametrize(
    ('sample', 'name'),
    [
        ('accounts', 'globalLongShortAccountRatio'),
        ('top-accounts', 'topLongShortAccountRatio'),
        ('top-positions', 'topLongShortPositionRatio'),
    ],
)
@pytest.mark.parametrize(
    ('prod', 'sym', 'spec'),
    [
        ('usdt_perpetual', 'BTCUSDT', product()),
        ('usdc_perpetual', 'BTCUSDC', product('BTCUSDC', quoteAsset='USDC', marginAsset='USDC')),
        ('usdt_futures', delivery.BINANCE_USDT, delivery.DATA[delivery.BINANCE_USDT]),
        ('coin_perpetual', 'BTCUSD_PERP', inverse.BN),
        ('coin_futures', delivery.BINANCE_COIN, delivery.DATA[delivery.BINANCE_COIN]),
    ],
)
def test_ratio_identity(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    sample: str,
    name: str,
    prod: str,
    sym: str,
    spec: dict[str, object],
) -> None:
    coin = prod.startswith('coin')
    size = sample == 'top-positions'
    host = 'dapi.binance.com' if coin else 'fapi.binance.com'
    api = Wire(monkeypatch, 'binance', host)
    ref = {'pair': 'BTCUSD'} if coin else {'symbol': sym}
    api.reply({'symbols': [spec]}, [BASE | ref | (POSITION if coin and size else ACCOUNT)])
    assert (
        run(CMD + prod + ACTION + sym + ' --sample ' + sample + ' --limit 1 --period 1h', '') == 0
    )
    method, url, h, body = api.calls[-1]
    assert method == 'GET'
    assert 'X-MBX-APIKEY' not in h
    assert not body
    assert url.startswith('https://' + host + '/futures/data/' + name + '?')
    expected = (
        {'pair': ['BTCUSD'], 'contractType': [spec['contractType']]} if coin else {'symbol': [sym]}
    )
    assert api.params() == expected | {'period': ['1h'], 'limit': ['1']}
    out = json.loads(capsys.readouterr().out)
    assert out['scope'] == ('pair_contract_type' if coin else 'symbol')
    assert out.get('contractType') == (spec['contractType'] if coin else None)
    assert out['cohort'] == (
        'all_traders' if sample == 'accounts' else 'top_20_percent_by_margin_balance'
    )
    assert out['shareDenominator'] == ('cohort_position_size' if size else 'cohort_accounts')
    assert out['data'] == [BASE | {'longShare': '0.1960', 'shortShare': '0.8002'}]


@pytest.mark.parametrize(
    'patch',
    [{'symbol': 'ETHUSDT'}, {'longAccount': '1.1'}, {'shortAccount': None}, {'timestamp': 15}],
)
def test_unrelated_or_invalid_ratio(
    monkeypatch: pytest.MonkeyPatch, patch: dict[str, object]
) -> None:
    api = public(monkeypatch, 'binance')
    api.reply([BASE | ACCOUNT | {'symbol': 'BTCUSDT'} | patch])
    assert run(CMD + 'usdt_perpetual' + ACTION + 'BTCUSDT', '') == 1


@pytest.mark.parametrize('patch', [{'pair': 'ETHUSD'}, {'contractType': 'NEXT_QUARTER'}])
def test_wrong_series(monkeypatch: pytest.MonkeyPatch, patch: dict[str, str]) -> None:
    api = Wire(monkeypatch, 'binance', 'dapi.binance.com')
    api.reply(inverse.SPEC['binance'], [BASE | ACCOUNT | {'pair': 'BTCUSD'} | patch])
    assert run(CMD + 'coin_perpetual' + ACTION + 'BTCUSD_PERP', '') == 1
