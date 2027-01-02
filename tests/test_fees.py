import json
import sys

import pytest

from votli.products.fees import rate

from tests.fixtures import spot as fx
from tests.fixtures.public import SYMBOLS, public
from tests.helpers import run
from tests.rest_helpers import Wire


def reply(venue: str, symbol: str, spot: bool) -> dict[str, object]:
    pair = {'maker': '0.002', 'taker': '0.003'}
    tier = pair | {'buyer': '0', 'seller': '0.0001'}
    item = {'makerFeeRate': pair['maker'], 'takerFeeRate': pair['taker']}
    return {
        'okx': {
            'code': '0',
            'data': [
                {
                    'instType': 'SPOT' if spot else 'SWAP',
                    'feeGroup': [pair | {'groupId': '1', 'taker': '-0.003'}],
                    'taker': 'bad',
                }
            ],
        },
        'binance': {
            'symbol': symbol,
            'standardCommission': tier,
            'specialCommission': tier,
            'taxCommission': tier,
            'discount': {
                'enabledForAccount': True,
                'enabledForSymbol': False,
                'discountAsset': 'BNB',
                'discount': '0.25',
                'id': 'PRIVATE',
            },
        }
        if spot
        else {'symbol': symbol, 'makerCommissionRate': '0.002', 'takerCommissionRate': '0.003'},
        'gate': {('' if spot else 'futures_') + k + '_fee': value for k, value in pair.items()},
        'bitget': {'code': '00000', 'data': item},
        'bybit': {
            'retCode': 0,
            'result': {
                'category': 'spot' if spot else 'linear',
                'list': [item | {'symbol': symbol}],
            },
        },
    }[venue] | {'uid': 'PRIVATE'}


@pytest.mark.parametrize('venue', list(SYMBOLS))
@pytest.mark.parametrize('spot', [False, True])
def test_fees(
    venue: str, spot: bool, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    if spot:
        api = Wire(monkeypatch, venue, fx.ORIGINS[venue])
        api.reply(fx.product(venue))
    else:
        api = public(monkeypatch, venue)
    api.login()
    sym = (fx.SYMBOLS if spot else SYMBOLS)[venue]
    api.reply(reply(venue, sym, spot))
    prefix = fx.prefix(venue) if spot else f'--venue {venue} '
    assert run(prefix + f'account get-fee-rates --symbol {sym}', '') == 0
    out = capsys.readouterr()
    for secret in ('PRIVATE', 'fake-key', 'fake-secret'):
        assert secret not in out.out + out.err
    res = json.loads(out.out)
    assert res['positiveMeans'] == ('rebate' if venue == 'okx' else 'charge')
    entry = res['data'][0]
    assert entry['maker'] == '0.002'
    assert entry['taker'] == ('-0.003' if venue == 'okx' else '0.003')
    assert len(api.calls) == 2
    method, url, headers, body = api.calls[-1]
    assert method == 'GET'
    assert 'fake-key' in headers.values()
    assert not body
    if venue == 'okx':
        assert api.params()['instId' if spot else 'instFamily'] == [sym.removesuffix('-SWAP')]
        assert '/account/trade-fee?' in url
    if venue == 'binance' and spot:
        assert entry['specialCommission']['seller'] == '0.0001'
        assert entry['discount']['enabledForSymbol'] is False
        assert entry['taxCommission']['buyer'] == '0'
    if venue == 'gate':
        assert api.params() == ({'currency_pair': [sym]} if spot else {'settle': ['usdt']})
    if venue == 'bitget':
        assert api.params()['businessType'] == ['spot' if spot else 'mix']


@pytest.mark.parametrize('value', ['NaN', '--1', '-', 'e-10', True, None])
def test_invalid_fees(value: object) -> None:
    with pytest.raises(ValueError, match='需要'):
        rate(value)


def test_wrong_fee_symbol(monkeypatch: pytest.MonkeyPatch) -> None:
    api = public(monkeypatch, 'bybit')
    api.login()
    api.reply(reply('bybit', 'OTHER', False))
    assert run('--venue bybit account get-fee-rates --symbol BTCUSDT', '') == 1


def test_unattended_fees_require_saved_profile(monkeypatch: pytest.MonkeyPatch) -> None:
    api = public(monkeypatch, 'okx')
    monkeypatch.setattr(sys.stdin, 'isatty', lambda: False)
    assert run(f'account get-fee-rates --symbol {SYMBOLS["okx"]}', '') != 0
    assert not api.calls
