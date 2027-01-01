import json
from typing import TYPE_CHECKING

import pytest

from tests.fixtures import bitget, bybit, gate, mexc
from tests.fixtures.binance import product
from tests.fixtures.public import HOSTS
from tests.helpers import PRODUCT, run
from tests.rest_helpers import Wire


if TYPE_CHECKING:
    from unittest.mock import Mock


@pytest.mark.parametrize(
    ('venue', 'payload', 'symbol', 'base'),
    [
        (
            'okx',
            {'code': '0', 'data': [PRODUCT, PRODUCT | {'settleCcy': 'USD'}]},
            'ANTHROPIC-USDT-SWAP',
            'anthropic',
        ),
        (
            'binance',
            {'symbols': [product(), product('ETHUSDT', contractType='CURRENT_QUARTER')]},
            'BTCUSDT',
            'btc',
        ),
        ('gate', [gate.PRODUCT, gate.PRODUCT | {'type': 'inverse'}], 'ETH_USDT', 'eth'),
        (
            'bitget',
            bitget.reply([bitget.PRODUCT, bitget.PRODUCT | {'symbolStatus': 'suspend'}]),
            'BTCUSDT',
            'btc',
        ),
        (
            'bybit',
            bybit.page(bybit.PRODUCT, bybit.PRODUCT | {'settleCoin': 'USDC'}),
            'BTCUSDT',
            'btc',
        ),
    ],
)
def test_lookup(
    venue: str,
    payload: object,
    symbol: str,
    base: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    wire: Mock,
) -> None:
    api = Wire(monkeypatch, venue, HOSTS[venue])
    api.reply(payload, payload)
    cmd = f'--venue {venue} market get-instruments --base {base}'
    assert run(cmd + ' --search usdt', '') == 0
    data = json.loads(capsys.readouterr().out)
    assert data['count'] == data['excluded'] == 1
    assert data['sourceCount'] == 2
    assert data['filtered'] == 0
    assert sum(data['exclusionReasons'].values()) == 1
    assert data['data'][0]['symbol'] == symbol
    assert data['data'][0]['quantity_unit'] == data['quantityUnit']
    assert run(cmd + ' --search unmatched', '') == 0
    miss = json.loads(capsys.readouterr().out)
    assert miss['data'] == []
    assert miss['filtered'] == 1
    assert miss['exclusionReasons'] == data['exclusionReasons']
    wire.credentials.assert_not_called()
    assert all(
        method == 'GET' and not body and not any('key' in h.lower() for h in headers)
        for method, _, headers, body in api.calls
    )


def test_catalog_counts_only_the_first_rejection_and_never_echoes_raw_fields(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    api = Wire(monkeypatch, 'mexc', 'api.mexc.com')
    pairs = [
        mexc.SPOT,
        mexc.SPOT | {'symbol': 'AAAUSDT', 'baseAsset': 'AAA', 'baseSizePrecision': '0'},
        mexc.SPOT | {'symbol': 'bad-name', 'isSpotTradingAllowed': False},
        mexc.SPOT | {'symbol': 'bad-name'},
        mexc.SPOT | {'baseAssetPrecision': 'untrusted-text'},
    ]
    api.reply({'symbols': pairs}, {'symbols': pairs[2:]})
    cmd = mexc.S + 'market get-instruments --base AAA'
    assert run(cmd, '') == 0
    report = json.loads(capsys.readouterr().out)
    assert report['sourceCount'] == 5
    assert report['filtered'] == report['count'] == report['unverifiedOrderRules'] == 1
    assert report['excluded'] == 3
    assert report['exclusionReasons'] == {'symbol': 1, 'invalidRules': 1, 'unavailable': 1}
    assert 'untrusted-text' not in str(report)
    assert run(cmd, '') == 1
    error = json.loads(capsys.readouterr().out)['error']['message']
    assert 'invalidRules=1' in error
    assert 'untrusted-text' not in error


def test_other_contracts_and_inactive_rows_are_distinct(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    api = Wire(monkeypatch, 'binance', HOSTS['binance'])
    api.reply(
        {
            'symbols': [
                product(),
                product('BTCUSDC', quoteAsset='USDC'),
                product('BTCUSDT_270326', contractType='CURRENT_QUARTER'),
                product('AAAUSDT', status='SETTLING'),
            ]
        }
    )
    assert run('--venue binance market get-instruments', '') == 0
    assert json.loads(capsys.readouterr().out)['exclusionReasons'] == {
        'product': 2,
        'unavailable': 1,
    }


def test_cursor(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    api = Wire(monkeypatch, 'bybit', HOSTS['bybit'])
    page = bybit.page(bybit.PRODUCT, cursor='x%3D')
    api.reply(page, bybit.page(bybit.PRODUCT | {'symbol': 'AAAUSDT', 'baseCoin': 'AAA'}))
    cmd = '--venue bybit market get-instruments'
    assert run(cmd, '') == 0
    assert [i['symbol'] for i in json.loads(capsys.readouterr().out)['data']] == [
        'AAAUSDT',
        'BTCUSDT',
    ]
    assert api.params()['cursor'] == ['x=']
    api.reply(page, page)
    assert run(cmd, '') == 1
    assert 'data' not in json.loads(capsys.readouterr().out)
    api.reply(page, bybit.page(bybit.PRODUCT))
    assert run(cmd, '') == 1


@pytest.mark.parametrize('arg', ['--base a/b', '--search 123?', '--base BTC --base XRP'])
def test_invalid_filter(arg: str) -> None:
    with pytest.raises(SystemExit) as exc:
        run('market get-instruments ' + arg, '')
    assert exc.value.code == 2
