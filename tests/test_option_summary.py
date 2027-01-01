"""Keep the OKX option surface scoped to one contract and the correct book."""

import json

import pytest

from tests.fixtures import options as opt
from tests.helpers import run
from tests.rest_helpers import Wire


COMMAND = opt.prefix('okx') + 'market get-option-summary --symbol '
QUOTE = {
    'instType': 'OPTION',
    'uly': 'BTC-USD',
    'instId': opt.OK,
    'ts': str(opt.NOW),
    'gammaBS': '0.000007048189996033755',
    'gamma': '-0.015',
    'bidVol': '0',
    'askVol': '',
    'fwdPx': '49328.78472042203347',
    'realVol': '0',
}


@pytest.mark.parametrize('linear', [False, True])
def test_summary(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], *, linear: bool
) -> None:
    api = Wire(monkeypatch, 'okx', opt.HOSTS['okx'])
    symbol = opt.LINEAR if linear else opt.OK
    family = symbol.rsplit('-', 3)[0]
    api.reply(
        opt.ok(
            opt.OKX
            | {
                'instId': symbol,
                'instFamily': family,
                'ctType': 'linear' if linear else 'inverse',
                'settleCcy': 'USD' if linear else 'BTC',
            }
        ),
        opt.ok(opt.TICKS | {'instFamily': family}),
    )
    api.reply(opt.ok(QUOTE | {'instId': symbol[:-1] + 'P'}, QUOTE | {'instId': symbol}))
    assert run(COMMAND + symbol, '') == 0
    event = json.loads(capsys.readouterr().out)
    assert api.params() == {'instFamily': [family], 'expTime': ['991225']}
    assert '/api/v5/public/opt-summary?' in api.calls[-1][1]
    assert not any(k.lower().startswith('ok-access') for k in api.calls[-1][2])
    assert event['scope'] == 'instrument'
    assert event['instId'] == symbol
    assert event['underlying'] == family
    assert event['product'] == 'option'
    (item,) = event['data']
    assert item['timestamp'] == opt.NOW
    for key in ('gamma', 'gammaBS', 'bidVol', 'fwdPx'):
        assert item[key] == QUOTE[key]
    assert item['askVol'] is None
    assert item['theta'] is None
    assert 'realVol' not in item


@pytest.mark.parametrize(
    'records',
    [
        [],
        [QUOTE, QUOTE],
        [QUOTE | {'instId': opt.LINEAR}],
        [QUOTE | {'instFamily': 'BTC-USD_UM'}],
        [QUOTE | {'uly': 'ETH-USD'}],
        [QUOTE | {'instType': 'SWAP'}],
        [QUOTE | {'ts': '0'}],
        [QUOTE | {'delta': 'Inf'}],
        [QUOTE | {'thetaBS': True}],
        [QUOTE | {'gamma': '', 'gammaBS': ''}],
    ],
)
def test_invalid_summary(monkeypatch: pytest.MonkeyPatch, records: list[object]) -> None:
    api = Wire(monkeypatch, 'okx', opt.HOSTS['okx'])
    opt.spec(api)
    api.reply(opt.ok(*records))
    assert run(COMMAND + opt.OK, '') == 1
    assert not api.queue


def test_other_option_books_do_not_inherit(monkeypatch: pytest.MonkeyPatch) -> None:
    api = Wire(monkeypatch, 'gate', opt.HOSTS['gate'])
    assert run(opt.prefix('gate') + 'market get-option-summary --symbol ' + opt.GA, '') == 3
    assert not api.calls
