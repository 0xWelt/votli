"""Standalone triggers signed with a synthetic mainnet identity."""

import asyncio
import json
from typing import TYPE_CHECKING, Literal

import pytest
from hyperliquid.utils.signing import order_request_to_order_wire, order_wires_to_order_action
from hyperliquid.utils.types import Cloid

from votli import create_exchange

from tests.fixtures.hyperliquid import (
    CASH,
    CLIENT,
    EXPIRES,
    META,
    NOW,
    ORDER,
    PERP,
    ROLE,
    USER,
    response,
    signed,
)
from tests.helpers import run
from tests.rest_helpers import Wire


if TYPE_CHECKING:
    from unittest.mock import Mock

    from votli.core.values import Row


OP = f'trade place-trigger-order --address {USER} --nonce {NOW} --expires-after {EXPIRES} --client-id {CLIENT} --symbol BTC --asset-id 0 --side sell --unit base --quantity 1 --trigger-type mark --reduce-only'
SL = OP + ' --trigger-direction down --trigger-price 96 --order-type market --execution-price 95'
CONTEXT = [META, [{'markPx': '100'}, {}, {}]]
POS = {'coin': 'BTC', 'szi': '1', 'leverage': {'type': 'cross', 'value': 3}}
ACCOUNT = {'assetPositions': [{'position': POS}]}
MISS = {'status': 'unknownOid'}
REST = {'resting': {'oid': 9384, 'cloid': CLIENT}}
STATE = ORDER | {
    'coin': 'BTC',
    'isTrigger': True,
    'reduceOnly': True,
    'origSz': '1.0',
    'sz': '1.0',
    'triggerPx': '96.0',
    'limitPx': '95.0',
    'orderType': 'Stop Market',
    'children': [],
}


@pytest.fixture
def api(monkeypatch: pytest.MonkeyPatch) -> Wire:
    return Wire(monkeypatch, 'hyperliquid', 'api.hyperliquid.xyz')


def report(status: str = 'open', **values: object) -> Row:
    return {
        'status': 'order',
        'order': {'status': status, 'order': STATE | values, 'statusTimestamp': NOW},
    }


def action(*, market: bool = True, buy: bool = False, up: bool = False) -> Row:
    kind: Literal['tp', 'sl'] = 'sl' if buy == up else 'tp'
    native = order_request_to_order_wire(
        {
            'coin': 'BTC',
            'is_buy': buy,
            'sz': 1.0,
            'limit_px': 95.0,
            'order_type': {
                'trigger': {'isMarket': market, 'triggerPx': 104.0 if up else 96.0, 'tpsl': kind}
            },
            'reduce_only': True,
            'cloid': Cloid.from_str(CLIENT),
        },
        0,
    )
    return dict(order_wires_to_order_action([native]))


@pytest.mark.parametrize('market', [False, True])
@pytest.mark.parametrize('buy', [False, True])
@pytest.mark.parametrize('up', [False, True])
def test_open(
    api: Wire, wire: Mock, capsys: pytest.CaptureFixture[str], *, market: bool, buy: bool, up: bool
) -> None:
    cmd = (
        PERP
        + OP.replace('sell', 'buy' if buy else 'sell')
        + (
            ' --trigger-direction up --trigger-price 104'
            if up
            else ' --trigger-direction down --trigger-price 96'
        )
        + (
            ' --order-type market --execution-price 95'
            if market
            else ' --order-type limit --price 95'
        )
    )
    intent = action(market=market, buy=buy, up=up)
    assert run(cmd, '') == 0
    assert json.loads(capsys.readouterr().out)['payload']['action'] == intent
    assert not api.calls
    signed(wire, intent)
    kind = ('Stop' if up == buy else 'Take Profit') + (' Market' if market else ' Limit')
    position = {'assetPositions': [{'position': POS | {'szi': '-1' if buy else '1'}}]}
    api.reply(
        META,
        CONTEXT,
        MISS,
        [],
        position,
        ROLE,
        response(REST),
        report(orderType=kind, side='B' if buy else 'A', triggerPx='104' if up else '96'),
    )
    assert run(cmd) == 0
    data = json.loads(capsys.readouterr().out)
    assert data['triggerActive']
    assert data['orderId'] == '9384'
    assert data['lookup'].endswith('--client-id ' + CLIENT)
    assert api.body(6)['action'] == intent
    assert api.body() == {'type': 'orderStatus', 'user': USER, 'oid': CLIENT}
    assert sum(c[1].endswith('/exchange') for c in api.calls) == 1


@pytest.mark.parametrize(
    ('ack', 'actual', 'exit_code'),
    [
        (REST, report('triggered'), 6),
        ('waitingForTrigger', report(), 0),
        (REST, report('triggered', sz='0.4'), 5),
        (REST, report('canceled'), 6),
        (REST, report(oid=20), 6),
        ('waitingForTrigger', report(oid=0), 6),
        (REST, report(triggerPx='95'), 6),
        (REST, report(reduceOnly=False), 6),
        (REST, report(orderType='Take Profit Market'), 6),
        (REST, report(isTrigger=False), 6),
        (REST, MISS, 6),
        (REST, TimeoutError(), 6),
        ({'error': 'private'}, None, 4),
        (None, None, 6),
    ],
)
def test_reconcile(
    api: Wire,
    wire: Mock,
    capsys: pytest.CaptureFixture[str],
    ack: object,
    actual: object,
    exit_code: int,
) -> None:
    signed(wire, action())
    api.reply(META, CONTEXT, MISS, [], ACCOUNT, ROLE, response(ack))
    if actual is not None:
        api.reply(actual)
    assert run(PERP + SL) == exit_code
    data = json.loads(capsys.readouterr().out)
    assert data['lookup'].endswith(CLIENT)
    assert 'private' not in str(data)
    assert not api.queue
    assert sum(c[1].endswith('/exchange') for c in api.calls) == 1


def test_guards(api: Wire, wire: Mock) -> None:
    assert run(CASH + SL.replace(' --reduce-only', '')) == 3
    assert run(PERP + SL.replace(' --reduce-only', '')) == 3
    assert run(PERP + SL + ' --price 95') == 1
    assert run(PERP + SL.replace(' --execution-price 95', '')) == 1
    assert not api.calls
    api.reply(META, CONTEXT)
    assert run(PERP + SL.replace('price 96', 'price 101'), '--check') == 1
    api.reply(META)
    assert run(PERP + SL.replace('price 96', 'price 96.11'), '--check') == 1
    api.reply(META, CONTEXT, report())
    assert run(PERP + SL) == 1
    api.reply(META, CONTEXT, MISS, [STATE | {'sz': '0.2'}], ACCOUNT)
    assert run(PERP + SL) == 1
    assert not api.queue
    wire.credentials.assert_not_called()


def test_python(api: Wire) -> None:
    async def check() -> None:
        async with create_exchange('hyperliquid', product='usdc_perpetual') as ex:
            data = await ex.trade.place_trigger_order(
                symbol='BTC',
                asset_id=0,
                side='sell',
                quantity='1',
                unit='base',
                address=USER,
                client_id=CLIENT,
                trigger_type='mark',
                trigger_price='96',
                trigger_direction='down',
                order_type='market',
                execution_price='95',
                reduce_only=True,
                check=True,
            )
            assert data.final['markPrice'] == '100'
            payload = data.final['payload']
            assert isinstance(payload, dict)
            assert payload['action'] == action()

    api.reply(META, CONTEXT)
    asyncio.run(check())
    assert len(api.calls) == 2
