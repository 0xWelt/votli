"""Signed Binance account queries for each additional product, without live credentials."""

import hmac
import json
from urllib.parse import urlsplit

import pytest

from tests.fixtures import binance, delivery
from tests.helpers import run
from tests.rest_helpers import Wire


LINEAR = ('usdc_perpetual', 'usdt_futures')
INVERSE = ('coin_perpetual', 'coin_futures')


def prefix(product: str) -> str:
    return f'--venue binance --product {product} account '


@pytest.fixture(params=LINEAR + INVERSE)
def product(request: pytest.FixtureRequest) -> str:
    return request.param


@pytest.fixture
def api(product: str, monkeypatch: pytest.MonkeyPatch) -> Wire:
    host = 'dapi.binance.com' if product in INVERSE else 'fapi.binance.com'
    wire = Wire(monkeypatch, 'binance', host)
    wire.login()
    return wire


@pytest.mark.parametrize('hedge', [True, False])
def test_account_mode(
    api: Wire, product: str, capsys: pytest.CaptureFixture[str], *, hedge: bool
) -> None:
    api.reply({'dualSidePosition': hedge, 'uid': 'hidden'})
    assert run(prefix(product) + 'get-position-mode', '') == 0
    path = ('/dapi' if product in INVERSE else '/fapi') + '/v1/positionSide/dual'
    ((method, url, headers, body),) = api.calls
    assert method == 'GET'
    assert not body
    assert headers['X-MBX-APIKEY']
    assert urlsplit(url).path == path
    assert api.params().keys() == {'timestamp', 'signature'}
    payload, signature = urlsplit(url).query.split('&signature=')
    assert hmac.digest(b'fake-secret', payload.encode(), 'sha256').hex() == signature
    raw = capsys.readouterr().out
    assert 'hidden' not in raw
    assert signature not in raw
    out = json.loads(raw)
    assert out['scope'] == 'account'
    assert out['product'] == product
    assert out['data'] == [
        {
            'positionMode': 'hedge' if hedge else 'one-way',
            'source': path,
            'sharedAcrossSymbols': True,
        }
    ]


def test_restrictions(api: Wire, product: str) -> None:
    cmd = prefix(product)
    assert run(cmd + 'get-position-mode --symbol BTCUSD_PERP', '') == 3
    assert run(cmd + 'set-position-mode --scope account --position-mode hedge', '') == 3
    assert not api.calls
    for value in ['true', 0, None]:
        api.reply({'dualSidePosition': value})
        assert run(cmd + 'get-position-mode', '') == 1


CONTRACTS = {
    'usdc_perpetual': binance.product('BTCUSDC', quoteAsset='USDC', marginAsset='USDC'),
    'usdt_futures': delivery.DATA[delivery.BINANCE_USDT],
}


def margin_cmd(product: str) -> str:
    return prefix(product) + 'get-margin-mode --symbol ' + str(CONTRACTS[product]['symbol'])


@pytest.mark.parametrize('product', LINEAR)
@pytest.mark.parametrize(('native', 'value'), [('CROSSED', 'cross'), ('ISOLATED', 'isolated')])
def test_symbol_margin(
    api: Wire, product: str, capsys: pytest.CaptureFixture[str], native: str, value: str
) -> None:
    spec = CONTRACTS[product]
    symbol = spec['symbol']
    api.reply(
        {'symbols': [spec]},
        [{'symbol': symbol, 'marginType': native, 'leverage': 15, 'private': 'not-shared'}],
    )
    assert run(margin_cmd(product), '') == 0
    raw = capsys.readouterr().out
    assert 'not-shared' not in raw
    result = json.loads(raw)
    assert result['scope'] == 'symbol'
    assert result['symbol'] == symbol
    assert result['product'] == product
    assert result['data'] == [
        {'marginMode': value, 'source': '/fapi/v1/symbolConfig', 'settle': spec['marginAsset']}
    ]
    public, signed = api.calls
    assert '/fapi/v1/exchangeInfo' in public[1]
    assert 'X-MBX-APIKEY' not in public[2]
    assert '/fapi/v1/symbolConfig?' in signed[1]
    assert signed[2]['X-MBX-APIKEY']
    assert api.params()['symbol'] == [symbol]
    assert 'pair' not in api.params()


@pytest.mark.parametrize('product', LINEAR)
def test_invalid_margin(api: Wire, product: str) -> None:
    spec = CONTRACTS[product]
    item = {'symbol': spec['symbol'], 'marginType': 'CROSSED'}
    for invalid in (
        [],
        [item, item],
        [item | {'symbol': 'BTCUSDT'}],
        [item | {'marginAsset': 'OTHER'}],
    ):
        api.reply({'symbols': [spec]}, invalid)
        assert run(margin_cmd(product), '') == 1
    api.reply({'symbols': [spec]}, [item | {'marginType': ''}])
    assert run(margin_cmd(product), '') == 3
    assert not api.queue


def test_margin_no_writes(api: Wire, product: str) -> None:
    if product in LINEAR:
        cmd = (
            margin_cmd(product).replace('get-margin-mode', 'set-margin-mode')
            + ' --margin-mode cross'
        )
    else:
        cmd = prefix(product) + 'get-margin-mode --symbol BTCUSD_PERP'
    assert run(cmd, '') == 3
    assert not api.calls


@pytest.mark.parametrize('product', LINEAR)
@pytest.mark.parametrize('hedge', [True, False])
def test_symbol_leverage(
    api: Wire, product: str, capsys: pytest.CaptureFixture[str], *, hedge: bool
) -> None:
    spec = CONTRACTS[product]
    cmd = margin_cmd(product).replace('get-margin-mode', 'get-leverage') + ' --margin-mode isolated'
    api.reply(
        {'symbols': [spec]},
        [{'symbol': spec['symbol'], 'marginType': 'ISOLATED', 'leverage': 17}],
        {'dualSidePosition': hedge},
    )
    assert run(cmd, '') == 0
    result = json.loads(capsys.readouterr().out)
    assert result['product'] == product
    assert result['symbol'] == spec['symbol']
    (row,) = result['data']
    assert row['long'] == row['short'] == '17'
    assert row['sharedAcrossSides']
    assert row['leverageSource'] == 'symbolConfig'
    assert row['positionMode'] == ('hedge' if hedge else 'one-way')
    assert row['settle'] == spec['marginAsset']
    assert api.params(1)['symbol'] == [spec['symbol']]
    assert [urlsplit(url).path for _, url, _, _ in api.calls] == [
        '/fapi/v1/exchangeInfo',
        '/fapi/v1/symbolConfig',
        '/fapi/v1/positionSide/dual',
    ]


@pytest.mark.parametrize('product', LINEAR)
def test_no_default_leverage(api: Wire, product: str) -> None:
    spec = CONTRACTS[product]
    cmd = margin_cmd(product).replace('get-margin-mode', 'get-leverage') + ' --margin-mode cross'
    assert run(cmd.replace('get-leverage', 'set-leverage') + ' --leverage 4', '') == 3
    assert not api.calls
    item = {'symbol': spec['symbol'], 'marginType': 'CROSSED', 'leverage': 12}
    for bad in (
        {'marginType': 'ISOLATED'},
        {'leverage': None},
        {'leverage': True},
        {'leverage': 0},
        {'leverage': '5'},
        {'symbol': 'BTCUSDT'},
    ):
        api.reply({'symbols': [spec]}, [item | bad])
        assert run(cmd, '') == 1
    assert not api.queue
