"""Gate scopes public risk tiers by settlement route and native contract."""

import json

import pytest

from tests.fixtures import delivery, gate, inverse
from tests.fixtures.public import HOSTS, public
from tests.helpers import run
from tests.rest_helpers import Wire


READ = 'market get-position-tiers --symbol '
FIRST = {
    'tier': 1,
    'maintenance_rate': '0.005',
    'initial_rate': '0.01',
    'leverage_max': '100',
    'risk_limit': '3',
}
NEXT = FIRST | {'tier': 2, 'risk_limit': '4.15', 'deduction': '0.0067'}


@pytest.mark.parametrize(
    ('prod', 'symbol', 'spec', 'route', 'unit'),
    [
        ('usdt_perpetual', gate.SYMBOL, gate.PRODUCT, 'futures/usdt', 'USDT'),
        ('coin_perpetual', 'BTC_USD', inverse.SPEC['gate'], 'futures/btc', 'BTC'),
        ('usdt_futures', delivery.GATE, delivery.DATA[delivery.GATE], 'delivery/usdt', 'USDT'),
    ],
)
def test_exact_tiers(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    prod: str,
    symbol: str,
    spec: object,
    route: str,
    unit: str,
) -> None:
    api = Wire(monkeypatch, 'gate', HOSTS['gate'])
    api.reply(spec, [FIRST, NEXT | {'contract': symbol, 'other': True}])
    assert run(gate.PREFIX + '--product ' + prod + ' ' + READ + symbol, '') == 0
    assert len(api.calls) == 2
    method, url, h, body = api.calls[-1]
    assert method == 'GET'
    assert not body
    assert 'SIGN' not in h
    assert url == 'https://api.gateio.ws/api/v4/' + route + '/risk_limit_tiers?contract=' + symbol
    result = json.loads(capsys.readouterr().out)
    assert result['tierUnit'] == unit
    assert result['quantityUnit'] == 'contract'
    assert result['data'] == [FIRST, NEXT]


@pytest.mark.parametrize(
    'items',
    [
        [],
        [FIRST, FIRST],
        *[
            [FIRST, NEXT | patch]
            for patch in [
                {'contract': 'WRONG'},
                {'tier': True},
                {'tier': 3},
                {'risk_limit': '2'},
                {'leverage_max': '0'},
                {'initial_rate': False},
                {'deduction': 'NaN'},
            ]
        ],
    ],
)
def test_bad_table(monkeypatch: pytest.MonkeyPatch, items: list[object]) -> None:
    api = public(monkeypatch, 'gate')
    api.reply(items)
    assert run(gate.PREFIX + READ + gate.SYMBOL, '') == 1
