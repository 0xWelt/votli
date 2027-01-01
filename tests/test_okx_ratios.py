"""Resolve long/short statistics against the exact instrument and reported population."""

import json

import pytest

from tests.fixtures import delivery, inverse
from tests.fixtures.public import HOSTS, public
from tests.helpers import ID, run
from tests.rest_helpers import Wire


COMMAND = 'market get-long-short-ratio --symbol '
POINT = ['1798810800000', '1.9612036887235075']


@pytest.mark.parametrize(
    ('sample', 'path', 'denominator'),
    [
        ('accounts', 'long-short-account-ratio-contract', 'short_accounts'),
        ('top-accounts', 'long-short-account-ratio-contract-top-trader', 'short_accounts'),
        ('top-positions', 'long-short-position-ratio-contract-top-trader', 'short_position_size'),
    ],
)
def test_exact_series(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    sample: str,
    path: str,
    denominator: str,
) -> None:
    api = public(monkeypatch, 'okx')
    api.reply(inverse.ok(POINT))
    assert run(COMMAND + ID + ' --sample ' + sample + ' --period 1Dutc --limit 1', '') == 0
    assert api.calls[-1][1].startswith(
        'https://openapi.okx.com/api/v5/rubik/stat/contracts/' + path + '?'
    )
    assert api.params() == {'period': ['1Dutc'], 'instId': [ID], 'limit': ['1']}
    assert all(c[0] == 'GET' and 'OK-ACCESS-KEY' not in c[2] for c in api.calls)
    out = json.loads(capsys.readouterr().out)
    assert out['sample'] == sample
    assert out['period'] == '1Dutc'
    assert out['baseUnit'] == 'ANTHROPIC'
    assert out['instId'] == ID
    assert out['ratioDenominator'] == denominator
    assert out['cohort'] == (
        'all_traders' if sample == 'accounts' else 'top_5_percent_by_open_position_value'
    )
    assert out['data'] == [{'timestamp': int(POINT[0]), 'longShortRatio': POINT[1]}]
    assert 'quantityUnit' not in out


@pytest.mark.parametrize(
    ('prod', 'item'),
    [('coin_perpetual', inverse.OK), ('coin_futures', delivery.DATA[delivery.OKX])],
)
def test_inverse_defaults(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    prod: str,
    item: dict[str, object],
) -> None:
    api = Wire(monkeypatch, 'okx', HOSTS['okx'])
    api.reply(inverse.ok(item), {'code': '0', 'data': []})
    assert run('--product ' + prod + ' ' + COMMAND + str(item['instId']), '') == 0
    assert api.params()['period'] == ['5m']
    out = json.loads(capsys.readouterr().out)
    assert out['sample'] == 'accounts'
    assert out['data'] == []


@pytest.mark.parametrize(
    'items', [[POINT, POINT], [['1', '1']], [POINT[:1]], [[POINT[0], '-0.1']], [[POINT[0], None]]]
)
def test_invalid_samples(monkeypatch: pytest.MonkeyPatch, items: object) -> None:
    api = public(monkeypatch, 'okx')
    api.reply({'code': '0', 'data': items})
    assert run(COMMAND + ID, '') == 1


@pytest.mark.parametrize('args', [' --period 1m', ' --sample elite', ' --limit 101'])
def test_unsupported_before_io(monkeypatch: pytest.MonkeyPatch, args: str) -> None:
    api = public(monkeypatch, 'okx')
    assert run(COMMAND + ID + args, '') == 3
    assert not api.calls
