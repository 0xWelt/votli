"""Check the UTA generation before attributing unified account settings."""

import json

import pytest

from tests.fixtures import bybit as by
from tests.helpers import run
from tests.rest_helpers import Wire


LINEAR = ('usdc_perpetual', 'usdt_futures')
INVERSE = ('coin_perpetual', 'coin_futures')
ALL = LINEAR + INVERSE


def prefix(product: str) -> str:
    return by.PREFIX + '--product ' + product + ' account '


@pytest.fixture
def api(monkeypatch: pytest.MonkeyPatch) -> Wire:
    wire = Wire(monkeypatch, 'bybit', 'api.bybit.com')
    wire.login()
    return wire


@pytest.mark.parametrize('product', ALL)
@pytest.mark.parametrize(
    ('native', 'mode'),
    [
        ('REGULAR_MARGIN', 'cross'),
        ('ISOLATED_MARGIN', 'isolated'),
        ('PORTFOLIO_MARGIN', 'portfolio'),
    ],
)
def test_unified(
    api: Wire, capsys: pytest.CaptureFixture[str], product: str, native: str, mode: str
) -> None:
    api.reply(by.reply({'marginMode': native, 'unifiedMarginStatus': 6, 'uid': 'private'}))
    assert run(prefix(product) + 'get-margin-mode', '') == 0
    out = capsys.readouterr().out
    assert 'private' not in out
    event = json.loads(out)
    assert event['product'] == product
    assert event['scope'] == 'account'
    assert event['data'] == [
        {
            'marginMode': mode,
            'nativeMarginMode': native,
            'pro': True,
            'utaVersion': '2.0',
            'unifiedMarginStatus': 6,
            'source': '/v5/account/info',
        }
    ]
    ((method, url, headers, body),) = api.calls
    assert method == 'GET'
    assert url.endswith('/v5/account/info')
    assert headers['X-BAPI-SIGN']
    assert not body


@pytest.mark.parametrize('product', ALL)
@pytest.mark.parametrize('level', [3, 4])
def test_uta_one(api: Wire, product: str, level: int, capsys: pytest.CaptureFixture[str]) -> None:
    api.reply(by.reply({'marginMode': 'REGULAR_MARGIN', 'unifiedMarginStatus': level}))
    code = run(prefix(product) + 'get-margin-mode', '')
    if product in INVERSE:
        assert code == 3
    else:
        assert code == 0
        row = json.loads(capsys.readouterr().out)['data'][0]
        assert row['utaVersion'] == '1.0'
        assert row['pro'] == (level == 4)


@pytest.mark.parametrize('product', ALL)
def test_scope_and_modes(api: Wire, product: str) -> None:
    assert run(prefix(product) + 'get-margin-mode --symbol BTCUSD', '') == 3
    assert run(prefix(product) + 'set-margin-mode --scope account --margin-mode cross', '') == 3
    assert not api.calls
    for version in (1, '6', True, 7, None):
        api.reply(by.reply({'unifiedMarginStatus': version, 'marginMode': 'REGULAR_MARGIN'}))
        assert run(prefix(product) + 'get-margin-mode', '') == 3
    api.reply(by.reply({'unifiedMarginStatus': 5, 'marginMode': 'unknown'}))
    assert run(prefix(product) + 'get-margin-mode', '') == 3
    assert not api.queue
