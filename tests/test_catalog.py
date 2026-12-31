import json
from typing import TYPE_CHECKING

import pytest

from tests import test_bitget, test_bybit, test_gate
from tests.binance_fixtures import product
from tests.helpers import PRODUCT, run
from tests.rest_helpers import Wire


if TYPE_CHECKING:
    from unittest.mock import Mock

HOSTS = {
    'okx': 'openapi.okx.com',
    'binance': 'fapi.binance.com',
    'bybit': 'api.bybit.com',
    'gate': 'api.gateio.ws',
    'bitget': 'api.bitget.com',
}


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
        ('gate', [test_gate.PRODUCT, test_gate.PRODUCT | {'type': 'inverse'}], 'ETH_USDT', 'eth'),
        (
            'bitget',
            test_bitget.reply(
                [test_bitget.PRODUCT, test_bitget.PRODUCT | {'symbolStatus': 'suspend'}]
            ),
            'BTCUSDT',
            'btc',
        ),
        (
            'bybit',
            test_bybit.page(test_bybit.PRODUCT, test_bybit.PRODUCT | {'settleCoin': 'USDC'}),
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
    assert data['data'][0]['symbol'] == symbol
    assert data['data'][0]['quantity_unit'] == data['quantityUnit']
    assert run(cmd + ' --search unmatched', '') == 0
    assert json.loads(capsys.readouterr().out)['data'] == []
    wire.credentials.assert_not_called()
    assert all(
        method == 'GET' and not body and not any('key' in h.lower() for h in headers)
        for method, _, headers, body in api.calls
    )


def test_cursor(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    api = Wire(monkeypatch, 'bybit', HOSTS['bybit'])
    page = test_bybit.page(test_bybit.PRODUCT, cursor='x%3D')
    api.reply(page, test_bybit.page(test_bybit.PRODUCT | {'symbol': 'AAAUSDT', 'baseCoin': 'AAA'}))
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
    api.reply(page, test_bybit.page(test_bybit.PRODUCT))
    assert run(cmd, '') == 1


@pytest.mark.parametrize('arg', ['--base a/b', '--search 123?', '--base BTC --base XRP'])
def test_invalid_filter(arg: str) -> None:
    with pytest.raises(SystemExit) as exc:
        run('market get-instruments ' + arg, '')
    assert exc.value.code == 2
