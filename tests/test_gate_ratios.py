"""Gate perpetual statistics preserve sample identity and exact published ratios."""

import json

import pytest

from tests.fixtures import delivery, gate, inverse
from tests.fixtures.public import HOSTS, public
from tests.helpers import run
from tests.rest_helpers import Wire


COMMAND = 'market get-long-short-ratio --symbol '
POINT = {
    'time': 1798810800,
    'lsr_account': 1.5,
    'top_lsr_account': '0.73978',
    'top_lsr_size': 0.0,
    'lsr_taker': 9,
    'open_interest': '12',
}


@pytest.mark.parametrize(
    ('sample', 'value'),
    [('accounts', '1.5'), ('top-accounts', '0.73978'), ('top-positions', '0.0')],
)
@pytest.mark.parametrize('coin', [True, False])
def test_contract_stats(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    sample: str,
    value: str,
    *,
    coin: bool,
) -> None:
    api = Wire(monkeypatch, 'gate', HOSTS['gate'])
    api.reply(inverse.SPEC['gate'] if coin else gate.PRODUCT, [POINT])
    sym = inverse.SYMBOLS['gate'] if coin else gate.SYMBOL
    prefix = inverse.prefix('gate') if coin else gate.PREFIX
    assert run(prefix + COMMAND + sym + ' --limit 2 --sample ' + sample + ' --period 1h', '') == 0
    route = 'btc' if coin else 'usdt'
    assert '/futures/' + route + '/contract_stats?' in api.calls[-1][1]
    assert 'SIGN' not in api.calls[-1][2]
    assert api.params() == {'contract': [sym], 'limit': ['2'], 'interval': ['1h']}
    out = json.loads(capsys.readouterr().out)
    assert out['instId'] == sym
    assert out['sample'] == sample
    assert out['data'] == [{'timestamp': 1798810800000, 'longShortRatio': value}]


@pytest.mark.parametrize(
    'bad',
    [
        [POINT, POINT],
        [POINT | {'contract': 'OTHER'}],
        [POINT | {'lsr_account': None}],
        [POINT | {'time': 1798810800000}],
    ],
)
def test_reject_unknown_statistics(monkeypatch: pytest.MonkeyPatch, bad: object) -> None:
    api = public(monkeypatch, 'gate')
    api.reply(bad)
    assert run(gate.PREFIX + COMMAND + gate.SYMBOL, '') == 1


def test_stats_scope(monkeypatch: pytest.MonkeyPatch) -> None:
    api = public(monkeypatch, 'gate')
    assert run(gate.PREFIX + COMMAND + gate.SYMBOL + ' --limit 2001', '') == 3
    assert run(delivery.prefix(delivery.GATE) + COMMAND + delivery.GATE, '') == 3
    assert not api.calls
