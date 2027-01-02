"""Account-level option reads use signed requests and no contract scope."""

import json
import sys

import pytest

from tests.fixtures import options as opt
from tests.helpers import run
from tests.rest_helpers import Wire


PATHS = {
    'okx': ('/api/v5/account/greeks', 'OK-ACCESS-SIGN', 'ccy'),
    'bybit': ('/v5/asset/coin-greeks', 'X-BAPI-SIGN', 'baseCoin'),
}
SIGNED = '-0.000000000000000000123'
OK = {'ccy': 'BTC', 'ts': str(opt.NOW), 'deltaBS': SIGNED, 'deltaPA': '0', 'thetaBS': ''}
BY = {'baseCoin': 'BTC', 'totalDelta': SIGNED, 'totalTheta': '', 'totalGamma': '0'}


@pytest.fixture(params=list(PATHS))
def api(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> Wire:
    wire = Wire(monkeypatch, request.param, opt.HOSTS[request.param])
    wire.login()
    return wire


def call(api: Wire, *items: object, all_coins: bool = False) -> int:
    api.reply(opt.ok(*items) if api.venue == 'okx' else opt.reply({'list': list(items)}))
    return run(
        opt.prefix(api.venue) + 'account get-greeks' + ('' if all_coins else ' --asset BTC'), ''
    )


@pytest.mark.parametrize('all_coins', [True, False])
def test_greeks(api: Wire, capsys: pytest.CaptureFixture[str], *, all_coins: bool) -> None:
    path, header, name = PATHS[api.venue]
    okx = api.venue == 'okx'
    first = OK if okx else BY
    items = [first]
    if all_coins:
        items.append(first | {name: 'ETH'})
    assert call(api, *items, all_coins=all_coins) == 0
    event = json.loads(capsys.readouterr().out)
    ((method, url, headers, body),) = api.calls
    assert method == 'GET'
    assert not body
    assert path in url
    assert headers[header]
    assert api.params() == ({} if all_coins else {name: ['BTC']})
    assert event['scope'] == 'account_asset'
    assert event['product'] == 'option'
    assert 'instId' not in event
    assert 'quantityUnit' not in event
    assert [r['asset'] for r in event['data']] == [i[name] for i in items]
    row = event['data'][0]
    if okx:
        assert row['timestamp'] == opt.NOW
        assert row['deltaBS'] == SIGNED
        assert row['deltaPA'] == '0'
        assert row['thetaBS'] is None
        assert event['basis'] == {'BS': 'USD', 'PA': 'asset'}
    else:
        assert row['timestamp'] is None
        assert row['totalDelta'] == SIGNED
        assert row['totalGamma'] == '0'
        assert row['totalTheta'] is None


def test_blank_and_absent(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    assert call(api) == 0
    assert json.loads(capsys.readouterr().out)['data'] == []
    item = (
        {'ccy': 'BTC', 'ts': str(opt.NOW), 'deltaBS': ''}
        if api.venue == 'okx'
        else {'baseCoin': 'BTC', 'totalDelta': ''}
    )
    assert call(api, item) == 0
    assert json.loads(capsys.readouterr().out)['data'][0]['asset'] == 'BTC'


def test_malformed(api: Wire) -> None:
    _, _, key = PATHS[api.venue]
    item = OK if api.venue == 'okx' else BY
    assert call(api, item, item, all_coins=True) == 1
    assert call(api, item | {key: 'ETH'}) == 1
    assert call(api, item | {key: '?'}, all_coins=True) == 1
    assert call(api, {key: 'BTC', 'ts': str(opt.NOW)}) == 1
    assert call(api, item | {'deltaBS': 'nan', 'totalDelta': False}) == 1
    if api.venue == 'okx':
        assert call(api, item | {'ts': '0'}) == 1


def test_saved_profile_without_terminal(api: Wire, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys.stdin, 'isatty', lambda: False)
    assert call(api) == 0
    assert len(api.calls) == 1
    assert api.calls[0][2][PATHS[api.venue][1]]


def test_other_book(monkeypatch: pytest.MonkeyPatch) -> None:
    wire = Wire(monkeypatch, 'gate', opt.HOSTS['gate'])
    assert run(opt.prefix('gate') + 'account get-greeks', '') == 3
    assert not wire.calls
