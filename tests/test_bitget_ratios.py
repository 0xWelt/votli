"""Bitget returns a venue-sized observation window, without a limit parameter."""

import json

import pytest

from tests.fixtures import bitget
from tests.fixtures.public import public
from tests.helpers import run


CMD = bitget.PREFIX + 'market get-long-short-ratio --symbol BTCUSDT'
ROW = {
    'ts': '1798810800000',
    'longAccountRatio': '0.62',
    'shortAccountRatio': '0.38',
    'longShortAccountRatio': '1.6315',
    'longPositionRatio': '0.44',
    'shortPositionRatio': '0.56',
    'longShortPositionRatio': '0.7857',
}


@pytest.mark.parametrize(
    ('sample', 'name', 'ratio', 'long_share', 'denominator'),
    [
        ('active-accounts', 'account', '1.6315', '0.62', 'short_accounts'),
        ('active-positions', 'position', '0.7857', '0.44', 'short_position_size'),
    ],
)
def test_active_series(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    sample: str,
    name: str,
    ratio: str,
    long_share: str,
    denominator: str,
) -> None:
    api = public(monkeypatch, 'bitget')
    api.reply(bitget.reply([ROW, ROW | {'ts': '1798724400000'}]))
    assert run(CMD + ' --period 1Dutc --sample ' + sample + ' --limit 1', '') == 0
    assert api.params() == {'symbol': ['BTCUSDT'], 'period': ['1Dutc']}
    method, url, headers, body = api.calls[-1]
    assert method == 'GET'
    assert not body
    assert 'ACCESS-KEY' not in headers
    assert '/api/v2/mix/market/' + name + '-long-short?' in url
    result = json.loads(capsys.readouterr().out)
    assert result['sourceCount'] == 2
    assert result['cohort'] == 'active_traders'
    assert result['ratioDenominator'] == denominator
    (latest,) = result['data']
    assert latest['timestamp'] == 1798810800000
    assert latest['longShortRatio'] == ratio
    assert latest['longShare'] == long_share


@pytest.mark.parametrize(
    'bad',
    [
        [ROW, ROW],
        [ROW | {'longAccountRatio': '1.2'}],
        [ROW | {'ts': '0'}],
        [ROW | {'symbol': 'ETHUSDT'}],
        [ROW | {'longShortAccountRatio': None}],
    ],
)
def test_invalid_observations(monkeypatch: pytest.MonkeyPatch, bad: object) -> None:
    api = public(monkeypatch, 'bitget')
    api.reply(bitget.reply(bad))
    assert run(CMD, '') == 1


def test_no_cross_market_inference(monkeypatch: pytest.MonkeyPatch) -> None:
    api = public(monkeypatch, 'bitget')
    assert run(CMD + ' --sample accounts', '') == 3
    assert run(CMD + ' --period 1d', '') == 3
    assert run('--product usdc_perpetual ' + CMD.replace('BTCUSDT', 'BTCPERP'), '') == 3
    assert not api.calls
