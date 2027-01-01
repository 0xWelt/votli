"""One coin per outcome side for inventory, exact orders, signatures and cancellations."""

import json
from typing import TYPE_CHECKING

import pytest

from tests.fixtures.hyperliquid import (
    ARG,
    BAL,
    CLIENT,
    EXPIRES,
    FILL,
    NOW,
    ORDER,
    ROLE,
    STATE,
    response,
    signed,
)
from tests.fixtures.hyperliquid_outcomes import ASSET, COIN, KEY, META, PREFIX, SIDE
from tests.helpers import run
from tests.rest_helpers import Wire


if TYPE_CHECKING:
    from unittest.mock import Mock

    from votli.core.values import Row


BINDING = SIDE + ARG + f' --asset-id {ASSET} --nonce {NOW} --expires-after {EXPIRES}'
BUY = (
    PREFIX
    + 'trade place-order'
    + BINDING
    + ' --side buy --price 0.61 --quantity 4 --unit base --client-id '
    + CLIENT
)
CANCEL = PREFIX + 'trade cancel-order' + BINDING + ' --order-id 9384'
INTENT: Row = {
    'type': 'order',
    'orders': [
        {
            'a': ASSET,
            'b': True,
            'p': '0.61',
            's': '4',
            'r': False,
            't': {'limit': {'tif': 'Gtc'}},
            'c': CLIENT,
        }
    ],
    'grouping': 'na',
}
LIVE = ORDER | {'coin': COIN, 'limitPx': '0.59', 'sz': '2'}
DETAIL = STATE | {'order': {'order': LIVE, 'status': 'open', 'statusTimestamp': NOW}}
TOKEN = {'coin': '+951', 'total': '4.0', 'hold': '2'}
USER_STATE = {'balances': [BAL, TOKEN, TOKEN | {'coin': '+211'}]}


@pytest.fixture
def api(monkeypatch: pytest.MonkeyPatch) -> Wire:
    return Wire(monkeypatch, 'hyperliquid', 'api.hyperliquid.xyz')


def test_inventory(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    api.reply(META, USER_STATE, META, USER_STATE, META, {'balances': [TOKEN, TOKEN]})
    assert run(PREFIX + 'account get-balance' + ARG + KEY, '') == 0
    data = json.loads(capsys.readouterr().out)
    assert data['data'] == [{'coin': 'USDC', 'total': '8.80', 'hold': '2.5'}]
    assert run(PREFIX + 'account get-positions' + ARG + KEY, '') == 0
    result = json.loads(capsys.readouterr().out)['data']
    assert result == [TOKEN | {'label': 'No', 'sideIndex': '1', 'assetId': ASSET}]
    assert api.body()['type'] == 'spotClearinghouseState'
    assert run(PREFIX + 'account get-positions' + ARG + KEY, '') != 0


def test_reconcile(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    api.reply([LIVE, ORDER], [FILL, FILL | {'coin': COIN, 'px': '0.59'}], DETAIL, STATE)
    for action in ('get-open-orders', 'get-fills'):
        assert run(PREFIX + 'trade ' + action + SIDE + ARG, '') == 0
        info = json.loads(capsys.readouterr().out)
        assert info['coin'] == COIN
        assert info['instId'] == '95'
        assert len(info['data']) == 1
    cmd = PREFIX + 'trade get-order' + SIDE + ARG + ' --client-id ' + CLIENT
    assert run(cmd, '') == 0
    assert json.loads(capsys.readouterr().out)['order']['coin'] == COIN
    assert run(cmd, '') != 0
    assert len(api.calls) == 4


def test_preview(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    assert run(BUY, '') == 0
    plan = json.loads(capsys.readouterr().out)
    assert plan['payload']['action'] == INTENT
    assert plan['sideIndex'] == '1'
    assert plan['assetId'] == ASSET
    assert plan['coin'] == COIN
    assert '--product prediction' in plan['lookup']
    assert '--outcome 1' in plan['lookup']
    assert not api.calls
    api.reply(META)
    assert run(BUY, '--check') == 0
    assert json.loads(capsys.readouterr().out)['label'] == 'No'


@pytest.mark.parametrize(
    ('reply', 'code'),
    [
        (response({'resting': {'oid': 9384, 'cloid': CLIENT}}), 0),
        (response({'filled': {'oid': 9384, 'totalSz': '2', 'avgPx': '0.58'}}), 5),
        (response({'filled': {'oid': 9384, 'totalSz': '5', 'avgPx': '0.58'}}), 6),
        (TimeoutError(), 6),
    ],
)
def test_submit(
    api: Wire, wire: Mock, capsys: pytest.CaptureFixture[str], reply: object, code: int
) -> None:
    _, signature = signed(wire, INTENT)
    api.reply(META, ROLE, reply, DETAIL)
    assert run(BUY) == code
    assert api.body()['action'] == INTENT
    assert len(api.calls) == 3
    streams = capsys.readouterr()
    assert str(signature['r']) not in streams.out + streams.err
    result = json.loads(streams.out)
    assert run(result['lookup'].removeprefix('vt '), '') == 0


def test_cancel(api: Wire, wire: Mock) -> None:
    native: Row = {'type': 'cancel', 'cancels': [{'a': ASSET, 'o': 9384}]}
    signed(wire, native)
    api.reply(META, DETAIL, ROLE, response('success', 'cancel'))
    assert run(CANCEL) == 0
    assert api.body()['action'] == native
    assert api.body(1)['type'] == 'orderStatus'


def test_wrong_side(api: Wire, wire: Mock) -> None:
    api.reply(META, STATE)
    assert run(CANCEL) == 1
    assert len(api.calls) == 2
    wire.credentials.assert_not_called()


@pytest.mark.parametrize(
    'cmd',
    [
        BUY.replace('outcome 1', 'outcome 0'),
        BUY.replace('0.61', '1.00'),
        BUY.replace('quantity 4', 'quantity 1.2'),
        BUY + ' --reduce-only',
        BUY + ' --order-type market',
        CANCEL.replace('symbol 95', 'symbol 96'),
    ],
)
def test_no_network(api: Wire, cmd: str) -> None:
    assert run(cmd) != 0
    assert not api.calls
