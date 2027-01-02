"""Offline HyperCore spot and perpetual subscriptions."""

import json
from typing import TYPE_CHECKING

import pytest

from votli.core.events import Exit
from votli.exchanges.hyperliquid import streams

from tests.fixtures.hyperliquid import CASH, META, PERP, SPOT
from tests.fixtures.streams import Script
from tests.helpers import run
from tests.rest_helpers import Wire


if TYPE_CHECKING:
    from votli.core.values import Row


TS = 1789300000000
TRADE: Row = {'coin': 'BTC', 'time': TS, 'side': 'B', 'px': '23.4', 'sz': '0.04', 'tid': 25}


def setup(monkeypatch: pytest.MonkeyPatch, *, spot: bool = False) -> Script:
    api = Wire(monkeypatch, 'hyperliquid', 'api.hyperliquid.xyz')
    api.reply(SPOT if spot else META)
    ws = Script()
    ws.install(monkeypatch)
    return ws


def ack(channel: str, coin: str, **opts: object) -> Row:
    return {
        'channel': 'subscriptionResponse',
        'data': {
            'method': 'subscribe',
            'subscription': {'type': channel, 'coin': coin, **opts},
        },
    }


@pytest.mark.parametrize(('prefix', 'coin', 'asset'), [(PERP, 'BTC', 0), (CASH, '@107', 10107)])
def test_trades(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    prefix: str,
    coin: str,
    asset: int,
) -> None:
    ws = setup(monkeypatch, spot=prefix == CASH)
    first = TRADE | {'coin': coin, 'users': ['buyer', 'seller']}
    approval = ack('trades', coin)
    ws.push(
        {'channel': 'pong'},
        {'channel': 'trades', 'data': [first, first, first | {'time': TS + 1, 'side': 'A'}]},
        approval,
    )
    assert run(prefix + 'market watch-trades', f'--symbol {coin} --duration 2 --max-events 2') == 0
    line, later, final = [json.loads(s) for s in capsys.readouterr().out.splitlines()]
    assert ws.opened == [streams.PUBLIC.endpoint]
    assert ws.sent.get_nowait() == approval['data']
    assert line['instId'] == coin
    assert line['assetId'] == asset
    assert line['quantityUnit'] == 'base'
    assert line['data'] == [
        {
            'tradeId': '25',
            'timestamp': TS,
            'price': '23.4',
            'quantity': '0.04',
            'side': 'B',
        }
    ]
    assert later['data'][0]['timestamp'] == TS + 1
    assert final['received'] == 2


def test_reject_wrong_coin(monkeypatch: pytest.MonkeyPatch) -> None:
    ws = setup(monkeypatch)
    cmd = PERP + 'market watch-trades --duration 1'
    assert run(cmd, '--symbol BTC --symbol ETH') == Exit.UNSUPPORTED
    assert run(cmd, '--symbol OLD') == Exit.FAILED
    assert not ws.opened


@pytest.mark.parametrize(
    'frame',
    [
        ack('trades', 'ETH'),
        {'channel': 'error', 'data': 'invalid subscription'},
        {'channel': 'trades', 'data': [TRADE | {'side': 'X'}]},
    ],
)
def test_reject_mismatch(monkeypatch: pytest.MonkeyPatch, frame: Row) -> None:
    ws = setup(monkeypatch)
    if frame['channel'] == 'trades':
        ws.push(ack('trades', 'BTC'))
    ws.push(frame)
    assert run(PERP + 'market watch-trades', '--symbol BTC --duration 1') == Exit.FAILED


CTX = {
    'markPx': '103.54',
    'midPx': None,
    'oraclePx': '103.7',
    'funding': '-0.012',
    'openInterest': '12.05',
}
CONTEXT = 'activeAssetCtx'


@pytest.mark.parametrize(
    ('name', 'field', 'expected'),
    [
        ('ticker', 'oraclePx', '103.7'),
        ('mark-price', 'price', '103.54'),
        ('funding-rate', 'rate', '-0.012'),
        ('open-interest', 'openInterest', '12.05'),
    ],
)
def test_perp_context(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    name: str,
    field: str,
    expected: str,
) -> None:
    ws = setup(monkeypatch)
    ws.push(ack(CONTEXT, 'BTC'), {'channel': CONTEXT, 'data': {'coin': 'BTC', 'ctx': CTX}})
    assert run(PERP + 'market watch-' + name, '--symbol BTC --duration 2 --max-events 1') == 0
    event = json.loads(capsys.readouterr().out.splitlines()[0])
    data = event['data'][0]
    assert data[field] == expected
    assert data.get('timestamp') is None
    assert data.get('nextFundingTime') is None
    assert 'indexPrice' not in data
    assert ws.sent.get_nowait()['subscription'] == {'type': CONTEXT, 'coin': 'BTC'}
    assert run(PERP + '--transport ws market get-' + name, '--symbol BTC') == Exit.UNSUPPORTED


@pytest.mark.parametrize(
    ('channel', 'inner', 'outcome'),
    [
        ('activeSpotAssetCtx', '@107', Exit.OK),
        (CONTEXT, '@107', Exit.FAILED),
        ('activeSpotAssetCtx', 'BTC', Exit.FAILED),
    ],
)
def test_spot_context(
    monkeypatch: pytest.MonkeyPatch, channel: str, inner: str, outcome: Exit
) -> None:
    ws = setup(monkeypatch, spot=True)
    ws.push(
        ack(CONTEXT, '@107'),
        {'channel': channel, 'data': {'coin': '@107', 'ctx': {'coin': inner, 'markPx': '55'}}},
    )
    assert run(CASH + 'market watch-funding-rate', '--symbol @107') == Exit.UNSUPPORTED
    assert (
        run(CASH + 'market watch-mark-price', '--symbol @107 --duration 2 --max-events 1')
        == outcome
    )
