"""Check isolated signed bracket reads without a Binance account."""

import hmac
import json
import sys
from urllib.parse import urlsplit

import pytest

from tests.fixtures import delivery, inverse
from tests.fixtures.binance import product
from tests.fixtures.public import public
from tests.helpers import run
from tests.rest_helpers import Wire


COMMAND = 'account get-leverage-brackets --symbol '
BASE = {'initialLeverage': 75, 'bracket': 1, 'maintMarginRatio': 0.0065, 'cum': 0}
LINEAR = BASE | {'notionalFloor': 0, 'notionalCap': 10000}
COIN = BASE | {'qtylFloor': 0, 'qtyCap': 50}
USDC = product('BTCUSDC', quoteAsset='USDC', marginAsset='USDC')


@pytest.mark.parametrize(
    ('name', 'sym', 'spec', 'unit'),
    [
        ('usdt_perpetual', 'BTCUSDT', product(), 'USDT'),
        ('usdc_perpetual', 'BTCUSDC', USDC, 'USDC'),
        ('usdt_futures', delivery.BINANCE_USDT, delivery.DATA[delivery.BINANCE_USDT], 'USDT'),
        ('coin_perpetual', 'BTCUSD_PERP', inverse.BN, 'BTC'),
        ('coin_futures', delivery.BINANCE_COIN, delivery.DATA[delivery.BINANCE_COIN], 'BTC'),
    ],
)
def test_account_brackets(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    name: str,
    sym: str,
    spec: object,
    unit: str,
) -> None:
    coin = unit == 'BTC'
    path = '/dapi/v2/leverageBracket' if coin else '/fapi/v1/leverageBracket'
    api = Wire(monkeypatch, 'binance', 'dapi.binance.com' if coin else 'fapi.binance.com')
    api.login()
    entry = {
        'symbol': sym,
        'notionalCoef': 1.5,
        'brackets': [COIN if coin else LINEAR],
        'label': 'hidden',
    }
    api.reply({'symbols': [spec]}, [entry] if coin else entry)
    assert run('--venue binance --product ' + name + ' ' + COMMAND + sym, '') == 0
    assert len(api.calls) == 2
    method, url, headers, body = api.calls[-1]
    assert method == 'GET'
    assert not body
    assert urlsplit(url).path == path
    assert headers['X-MBX-APIKEY'] == 'fake-key'
    assert 'X-MBX-APIKEY' not in api.calls[0][2]
    payload, signature = urlsplit(url).query.split('&signature=')
    assert hmac.digest(b'fake-secret', payload.encode(), 'sha256').hex() == signature
    assert api.params()['symbol'] == [sym]
    assert 'pair' not in api.params()
    raw = capsys.readouterr().out
    assert 'hidden' not in raw
    assert signature not in raw
    assert 'fake-' not in raw
    out = json.loads(raw)
    assert out['tierUnit'] == unit
    assert out['instId'] == sym
    assert out['basis'] == ('base_quantity' if coin else 'notional')
    assert out['scope'] == 'account_symbol'
    assert out['notionalCoef'] == '1.5'
    assert out['data'] == [
        {
            'bracket': 1,
            'initialLeverage': 75,
            'floor': '0',
            'cap': '50' if coin else '10000',
            'maintMarginRatio': '0.0065',
            'cum': '0',
        }
    ]


def test_multiple_brackets(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    api = public(monkeypatch, 'binance')
    api.login()
    api.reply(
        [
            {
                'symbol': 'BTCUSDT',
                'brackets': [
                    LINEAR,
                    LINEAR
                    | {
                        'bracket': 2,
                        'notionalFloor': 10000,
                        'notionalCap': 25000,
                        'cum': 12.5,
                    },
                ],
            }
        ]
    )
    assert run('--venue binance ' + COMMAND + 'BTCUSDT', '') == 0
    report = json.loads(capsys.readouterr().out)
    assert 'notionalCoef' not in report
    assert report['data'][1]['cum'] == '12.5'


@pytest.mark.parametrize(
    'patch',
    [
        {'symbol': 'ETHUSDT'},
        {'notionalCoef': 0},
        {'brackets': []},
        {'brackets': [COIN]},
        {'brackets': [LINEAR, LINEAR]},
        *[
            {'brackets': [LINEAR | v]}
            for v in (
                {'initialLeverage': True},
                {'notionalFloor': 1},
                {'notionalCap': -1},
                {'maintMarginRatio': 'NaN'},
            )
        ],
    ],
)
def test_bad_brackets(monkeypatch: pytest.MonkeyPatch, patch: dict[str, object]) -> None:
    api = public(monkeypatch, 'binance')
    api.login()
    api.reply({'symbol': 'BTCUSDT', 'brackets': [LINEAR]} | patch)
    assert run('--venue binance ' + COMMAND + 'BTCUSDT', '') == 1


def test_unattended_brackets_require_saved_profile(monkeypatch: pytest.MonkeyPatch) -> None:
    api = public(monkeypatch, 'binance')
    monkeypatch.setattr(sys.stdin, 'isatty', lambda: False)
    assert run('--venue binance ' + COMMAND + 'BTCUSDT', '') != 0
    assert not api.calls


@pytest.mark.parametrize('both', [True, False])
def test_coin_floor_identity(monkeypatch: pytest.MonkeyPatch, *, both: bool) -> None:
    api = Wire(monkeypatch, 'binance', 'dapi.binance.com')
    api.login()
    terms = dict(COIN, qtyFloor=0)
    if not both:
        del terms['qtylFloor']
    api.reply(inverse.SPEC['binance'], {'symbol': 'BTCUSD_PERP', 'brackets': [terms]})
    assert run(inverse.prefix('binance') + COMMAND + 'BTCUSD_PERP', '') == (1 if both else 0)
