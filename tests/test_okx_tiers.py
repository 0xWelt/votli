"""Public OKX tier lookups require an explicit family and margin context."""

import json

import pytest

from tests.fixtures import delivery, inverse, options
from tests.fixtures.public import HOSTS, public
from tests.helpers import ID, PRODUCT, run
from tests.rest_helpers import Wire


COMMAND = 'market get-position-tiers --symbol '
FIRST = {
    'instId': '',
    'tier': '1',
    'minSz': '0',
    'maxSz': '12000',
    'mmr': '0.0065',
    'imr': '0.05',
    'maxLever': '20',
    'optMgnFactor': '0',
    'instFamily': 'ANTHROPIC-USDT',
}
SECOND = FIRST | {'tier': '2', 'minSz': '12000.1', 'maxSz': '24000'}


@pytest.mark.parametrize(
    ('product', 'symbol', 'kind'),
    [
        ('usdt_perpetual', ID, 'SWAP'),
        ('coin_perpetual', inverse.SYMBOLS['okx'], 'SWAP'),
        ('coin_futures', delivery.OKX, 'FUTURES'),
        ('option', options.OK, 'OPTION'),
    ],
)
@pytest.mark.parametrize('mode', ['cross', 'isolated'])
def test_family_tiers(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    product: str,
    symbol: str,
    kind: str,
    mode: str,
) -> None:
    api = Wire(monkeypatch, 'okx', HOSTS['okx'])
    if product == 'option':
        options.spec(api)
    elif product == 'coin_perpetual':
        api.reply(inverse.SPEC['okx'])
    elif product == 'coin_futures':
        api.reply(inverse.ok(delivery.DATA[delivery.OKX]))
    else:
        api.reply(options.ok(PRODUCT))
    family = 'ANTHROPIC-USDT' if symbol == ID else 'BTC-USD'
    extra = {'instFamily': family}
    if product == 'option':
        extra.update(maxLever='0', imr='0', mmr='0', optMgnFactor='1.12')
    api.reply(options.ok(FIRST | extra, SECOND | extra))
    assert (
        run(
            '--venue okx --product ' + product + ' ' + COMMAND + symbol + ' --margin-mode ' + mode,
            '',
        )
        == 0
    )
    assert api.params() == {'instFamily': [family], 'tdMode': [mode], 'instType': [kind]}
    assert '/api/v5/public/position-tiers?' in api.calls[-1][1]
    assert all(c[0] == 'GET' and 'OK-ACCESS-KEY' not in c[2] for c in api.calls)
    out = json.loads(capsys.readouterr().out)
    assert out['instId'] == symbol
    assert out['instFamily'] == family
    assert out['scope'] == 'instrument_family'
    assert out['tierUnit'] == 'contract'
    assert out['marginMode'] == mode
    first, second = out['data']
    assert second['minSz'] == '12000.1'
    assert first['maxSz'] == '12000'
    if product == 'option':
        assert first['optMgnFactor'] == '1.12'
        assert 'maxLever' not in first
    else:
        assert first['maxLever'] == '20'
        assert first['mmr'] == '0.0065'
        assert first['imr'] == '0.05'
        assert 'optMgnFactor' not in first


@pytest.mark.parametrize(
    'patch',
    [
        {'tier': '1'},
        {'minSz': '11999'},
        {'maxSz': '12000'},
        {'instFamily': 'OTHER'},
        {'instId': ID},
        {'tdMode': 'isolated'},
        {'imr': '-2'},
        {'maxLever': ''},
    ],
)
def test_reject_invalid_tiers(monkeypatch: pytest.MonkeyPatch, patch: dict[str, str]) -> None:
    api = public(monkeypatch, 'okx')
    api.reply(options.ok(FIRST, SECOND | patch))
    assert run(COMMAND + ID + ' --margin-mode cross', '') == 1


def test_require_mode_and_nonempty_tiers(monkeypatch: pytest.MonkeyPatch) -> None:
    api = public(monkeypatch, 'okx')
    with pytest.raises(SystemExit):
        run(COMMAND + ID, '')
    assert not api.calls
    api.reply(options.ok())
    assert run(COMMAND + ID + ' --margin-mode cross', '') == 1
