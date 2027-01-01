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


SYMBOLS = {
    'usdc_perpetual': 'BTCPERP',
    'usdt_futures': 'BTCUSDT-25DEC99',
    'coin_perpetual': 'BTCUSD',
    'coin_futures': 'BTCUSDZ99',
}
SETTING = {'positionIdx': 1, 'side': 'Sell', 'leverage': '3.5'}


def leverage(product: str, mode: str = 'isolated') -> str:
    return prefix(product) + 'get-leverage --symbol ' + SYMBOLS[product] + ' --margin-mode ' + mode


@pytest.mark.parametrize('product', ALL)
def test_configured(api: Wire, product: str, capsys: pytest.CaptureFixture[str]) -> None:
    category = 'inverse' if product in INVERSE else 'linear'
    sym = SYMBOLS[product]
    entries = [
        SETTING | {'symbol': sym},
        SETTING | {'symbol': sym, 'positionIdx': 2, 'leverage': '4'},
    ]
    api.reply(
        by.reply({'marginMode': 'ISOLATED_MARGIN', 'unifiedMarginStatus': 5}),
        by.reply({'list': entries, 'category': category}),
    )
    assert run(leverage(product), '') == 0
    assert len(api.calls) == 2
    assert '/position/symbol-info?' in api.calls[1][1]
    assert api.params() == {'symbol': [sym], 'category': [category]}
    out = json.loads(capsys.readouterr().out)['data'][0]
    assert out['leverageSource'] == 'isolated_setting'
    assert out['available']
    assert out['positionIdx'] == [1, 2]
    assert out['positionMode'] == 'hedge'
    assert out['long'] == '3.5'
    assert out['short'] == '4'
    assert out['utaVersion'] == '2.0'


@pytest.mark.parametrize('product', ALL)
def test_open_side_only(api: Wire, product: str, capsys: pytest.CaptureFixture[str]) -> None:
    category = 'inverse' if product in INVERSE else 'linear'
    sym = SYMBOLS[product]
    entries = [
        SETTING | {'symbol': sym, 'size': '0', 'side': '', 'leverage': '20'},
        SETTING | {'symbol': sym, 'size': '5', 'positionIdx': 2, 'leverage': '4'},
    ]
    api.reply(
        by.reply({'marginMode': 'REGULAR_MARGIN', 'unifiedMarginStatus': 5}),
        by.reply({'list': entries, 'category': category}),
    )
    assert run(leverage(product, 'cross'), '') == 0
    assert '/position/list?' in api.calls[1][1]
    assert api.params() == {'symbol': [sym], 'category': [category]}
    out = json.loads(capsys.readouterr().out)['data'][0]
    assert out['leverageSource'] == 'open_position'
    assert out['short'] == '4'
    assert out['long'] is None


@pytest.mark.parametrize('product', ALL)
def test_portfolio_and_writes(api: Wire, product: str) -> None:
    api.reply(by.reply({'marginMode': 'PORTFOLIO_MARGIN', 'unifiedMarginStatus': 5}))
    assert run(leverage(product, 'cross'), '') == 3
    assert run(leverage(product).replace('get-leverage', 'set-leverage') + ' --leverage 3', '') == 3
    assert len(api.calls) == 1


def test_empty_and_net(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    settings = by.reply({'marginMode': 'ISOLATED_MARGIN', 'unifiedMarginStatus': 4})
    api.reply(
        settings, by.page(), settings, by.page(SETTING | {'symbol': 'BTCPERP', 'positionIdx': 0})
    )
    cmd = leverage('usdc_perpetual')
    assert run(cmd, '') == 0
    out = json.loads(capsys.readouterr().out)['data'][0]
    assert out['positionMode'] is None
    assert not out['available']
    assert run(cmd, '') == 0
    net = json.loads(capsys.readouterr().out)['data'][0]
    assert net['long'] == net['short'] == '3.5'
    assert net['positionIdx'] == [0]


def test_invalid_leverage(api: Wire) -> None:
    item: dict[str, object] = SETTING | {'symbol': 'BTCPERP'}
    for reply in (
        by.page(item, item),
        by.page(item, item | {'positionIdx': 0}),
        by.page(item | {'positionIdx': True}),
        by.page(item | {'symbol': 'BTCUSDT'}),
        by.page(item | {'leverage': ''}),
        by.page(item, cursor='more'),
        by.reply({'category': 'inverse', 'list': [item]}),
    ):
        api.reply(by.reply({'marginMode': 'ISOLATED_MARGIN', 'unifiedMarginStatus': 5}), reply)
        assert run(leverage('usdc_perpetual'), '') == 1
    api.reply(
        by.reply({'marginMode': 'REGULAR_MARGIN', 'unifiedMarginStatus': 5}),
        by.page(item | {'size': '1'}),
    )
    assert run(leverage('usdc_perpetual', 'cross'), '') == 1
