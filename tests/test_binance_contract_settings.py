"""Signed Binance account queries for each additional product, without live credentials."""

import hmac
import json
from urllib.parse import urlsplit

import pytest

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
