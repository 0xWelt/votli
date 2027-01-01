"""Public HTX top trader cohorts. Delivery is a series across expiries."""

import json

import pytest

from tests.fixtures import delivery, htx, inverse
from tests.helpers import run
from tests.rest_helpers import Wire


POINT = {'ts': 1798810800000, 'buy_ratio': 0.32, 'sell_ratio': 0.16, 'locked_ratio': 0.52}
LINEAR = {'symbol': 'BTC', 'pair': 'BTC-USDT', 'contract_code': 'BTC-USDT', 'business_type': 'swap'}
SWAP = '/linear-swap-api/v1/swap_elite_'
CMD = 'market get-long-short-ratio --symbol '


@pytest.mark.parametrize(
    ('prod', 'spec', 'prefix', 'info'),
    [
        ('usdt_perpetual', htx.SPEC, SWAP, LINEAR),
        (
            'usdt_futures',
            delivery.DATA[delivery.HTX_USDT],
            SWAP,
            LINEAR | {'contract_code': 'BTC-USDT-FUTURES', 'business_type': 'futures'},
        ),
        (
            'coin_perpetual',
            inverse.HT,
            '/swap-api/v1/swap_elite_',
            {'contract_code': 'BTC-USD', 'symbol': 'BTC'},
        ),
        (
            'coin_futures',
            delivery.DATA[delivery.HTX_COIN],
            '/api/v1/contract_elite_',
            {'symbol': 'BTC'},
        ),
    ],
)
@pytest.mark.parametrize('sample', ['top-accounts', 'top-positions'])
def test_htx_scope(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    prod: str,
    spec: dict[str, object],
    prefix: str,
    info: dict[str, str],
    sample: str,
) -> None:
    api = Wire(monkeypatch, 'htx', 'api.hbdm.com')
    api.reply(htx.ok([spec]), htx.ok(info | {'list': [POINT, POINT | {'ts': 1798810500000}]}))
    cmd = htx.P + '--product ' + prod + ' ' + CMD + str(spec['contract_code'])
    assert run(cmd + ' --sample ' + sample + ' --limit 1', '') == 0
    key = 'symbol' if prod == 'coin_futures' else 'contract_code'
    suffix = 'account_ratio' if sample == 'top-accounts' else 'position_ratio'
    assert api.calls[-1][1].startswith('https://api.hbdm.com' + prefix + suffix + '?')
    assert api.params() == {key: [info[key]], 'period': ['5min']}
    out = json.loads(capsys.readouterr().out)
    assert out['scope'] == ('delivery_family' if prod.endswith('futures') else 'symbol')
    assert out['sourceCount'] == 2
    assert out['seriesId'] == info[key]
    (point,) = out['data']
    assert point['timestamp'] == POINT['ts']
    assert point['longShare'] == '0.32'
    assert point['shortShare'] == '0.16'
    assert 'longShortRatio' not in point
    assert point.get('lockedShare') == ('0.52' if sample == 'top-accounts' else None)


@pytest.mark.parametrize(
    'patch',
    [
        {'business_type': 'futures'},
        {'pair': 'ETH-USDT'},
        {'contract_code': 'BTC-USD'},
        {'list': [POINT, POINT]},
        {'list': [POINT | {'locked_ratio': None}]},
        {'list': [POINT | {'locked_ratio': 1.1}]},
    ],
)
def test_bad_series(monkeypatch: pytest.MonkeyPatch, patch: dict[str, object]) -> None:
    api = Wire(monkeypatch, 'htx', 'api.hbdm.com')
    api.reply(htx.ok([htx.SPEC]), htx.ok(LINEAR | {'list': [POINT]} | patch))
    assert run(htx.P + CMD + htx.SYM, '') == 1
