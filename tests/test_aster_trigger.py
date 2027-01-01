"""Intercept Aster V3 trigger verification, signing and reconciliation."""

import asyncio
import json
from typing import TYPE_CHECKING
from urllib.parse import parse_qs

import pytest

from votli import create_exchange
from votli.core import transport

from tests.fixtures.aster import (
    ASSET,
    CASH,
    ORDER,
    PERP,
    SYMBOL,
    USER,
    connect,
    endpoint,
    product,
    sign,
)
from tests.helpers import run


if TYPE_CHECKING:
    from unittest.mock import Mock


TYPES = [
    'LIMIT',
    'MARKET',
    'STOP',
    'STOP_MARKET',
    'TAKE_PROFIT',
    'TAKE_PROFIT_MARKET',
    'TRAILING_STOP_MARKET',
]
CAT = {'symbols': [product() | {'orderTypes': TYPES, 'triggerProtect': '0.02'}]}
REF = {'symbol': SYMBOL, 'markPrice': '100'}
LAST = {'symbol': SYMBOL, 'lastPrice': '100'}
MODE = {'dualSidePosition': True}
SHORT = {'positionSide': 'SHORT', 'symbol': SYMBOL, 'positionAmt': '-2'}
BASE = ASSET + ' --position-side short --side buy --client-id test:1 --trigger-type mark'
T = 'trade place-trigger-order' + BASE + ' --trigger-price 102 --trigger-direction up'
SIZE = ' --unit base --quantity 1'
STOP = T + ' --order-type market' + SIZE
TRAIL = 'trade place-trailing-stop' + BASE + SIZE + ' --callback-pct 0.5'
ACK = ORDER | {
    'positionSide': 'SHORT',
    'status': 'NEW',
    'executedQty': '0',
    'type': 'STOP_MARKET',
    'origType': 'STOP_MARKET',
    'stopPrice': '102.0',
    'priceProtect': False,
    'closePosition': False,
    'workingType': 'MARK_PRICE',
}


@pytest.mark.parametrize(
    ('side', 'direction', 'kind'),
    [
        ('buy', 'up', 'STOP'),
        ('buy', 'down', 'TAKE_PROFIT'),
        ('sell', 'up', 'TAKE_PROFIT'),
        ('sell', 'down', 'STOP'),
    ],
)
@pytest.mark.parametrize('limit', [True, False])
def test_conditions(
    monkeypatch: pytest.MonkeyPatch,
    wire: Mock,
    capsys: pytest.CaptureFixture[str],
    side: str,
    direction: str,
    kind: str,
    *,
    limit: bool,
) -> None:
    api = connect(monkeypatch, cash=False)
    trigger = '102' if direction == 'up' else '98'
    cmd = (
        PERP
        + T.replace('buy', side).replace('up', direction).replace('102', trigger)
        + SIZE
        + (' --order-type limit --price 101.1' if limit else ' --order-type market')
        + ' --price-protect'
        + sign(wire)
    )
    assert run(cmd, '') == 0
    typ = kind if limit else kind + '_MARKET'
    data = json.loads(capsys.readouterr().out)['order']
    assert data['type'] == typ
    assert data['priceProtect'] == 'TRUE'
    assert ('price' in data) == limit
    assert ('timeInForce' in data) == limit
    assert not api.calls
    reply = ACK | {
        'side': side.upper(),
        'price': '101.10' if limit else '0',
        'timeInForce': 'GTC',
        'type': typ,
        'origType': typ,
        'stopPrice': trigger,
        'priceProtect': True,
    }
    api.reply(CAT, REF, [], MODE)
    if side == 'buy':
        api.reply([SHORT])
    api.reply(reply)
    assert run(cmd) == 0
    result = json.loads(capsys.readouterr().out)
    assert result['nativeStatus'] == 'NEW'
    assert result['lookup'].endswith('--client-id=test:1')
    assert api.calls[-1][1] == endpoint(False) + 'order'
    sent = parse_qs(api.calls[-1][3].decode())
    assert {k: sent[k][0] for k in data} == data
    assert wire.credentials.call_count == len(api.calls) - 2
    assert sum(c[0] == 'POST' for c in api.calls) == 1


@pytest.mark.parametrize(
    ('reply', 'code'),
    [
        (ACK | {'status': 'PARTIALLY_FILLED', 'type': 'MARKET', 'executedQty': '0.2'}, 5),
        (ACK | {'status': 'FILLED', 'type': 'MARKET', 'executedQty': '1'}, 0),
        (ACK | {'status': 'EXPIRED'}, 4),
        (ACK | {'clientOrderId': 'wrong'}, 6),
        (ACK | {'origType': 'MARKET'}, 6),
        (ACK | {'workingType': 'CONTRACT_PRICE'}, 6),
        (ACK | {'priceProtect': True}, 6),
        (ACK | {'stopPrice': '101'}, 6),
        (ACK | {'closePosition': True}, 6),
        (transport.Response(400, b'{"code":-2021}'), 4),
        (TimeoutError(), 6),
    ],
)
def test_receipts(
    monkeypatch: pytest.MonkeyPatch,
    wire: Mock,
    capsys: pytest.CaptureFixture[str],
    reply: object,
    code: int,
) -> None:
    api = connect(monkeypatch, cash=False)
    api.reply(CAT, REF, [], MODE, [SHORT], reply)
    assert run(PERP + STOP + sign(wire)) == code
    assert 'get-order' in json.loads(capsys.readouterr().out)['lookup']
    assert not api.queue
    assert sum(c[0] == 'POST' for c in api.calls) == 1


def test_close_all(monkeypatch: pytest.MonkeyPatch, wire: Mock) -> None:
    api = connect(monkeypatch, cash=False)
    cmd = PERP + T + ' --order-type market --full-position' + sign(wire)
    api.reply(
        CAT,
        REF,
        [],
        MODE,
        [SHORT],
        ACK | {'closePosition': True, 'origQty': '0', 'reduceOnly': True},
    )
    assert run(cmd) == 0
    data = parse_qs(api.calls[-1][3].decode())
    assert data['closePosition'] == ['true']
    assert not data.keys() & {'reduceOnly', 'quantity', 'price', 'timeInForce'}
    api.reply(CAT, REF, [ACK | {'clientOrderId': 'prior'}], MODE, [SHORT])
    assert run(cmd) == 1
    assert not api.queue
    assert sum(c[0] == 'POST' for c in api.calls) == 1


@pytest.mark.parametrize('activation', [True, False])
def test_trailing(
    monkeypatch: pytest.MonkeyPatch,
    wire: Mock,
    capsys: pytest.CaptureFixture[str],
    *,
    activation: bool,
) -> None:
    api = connect(monkeypatch, cash=False)
    cmd = (
        PERP
        + TRAIL.replace('mark', 'last').replace('short', 'both')
        + ' --reduce-only'
        + (' --activation-price 96' if activation else '')
        + sign(wire)
    )
    rec = ACK | {
        'type': 'TRAILING_STOP_MARKET',
        'origType': 'TRAILING_STOP_MARKET',
        'priceRate': '0.50',
        'activatePrice': '96' if activation else '100',
        'positionSide': 'BOTH',
        'reduceOnly': True,
        'workingType': 'CONTRACT_PRICE',
    }
    api.reply(CAT, LAST, [], {'dualSidePosition': False}, [SHORT | {'positionSide': 'BOTH'}], rec)
    assert run(cmd) == 0
    assert json.loads(capsys.readouterr().out)['priceRate'] == '0.50'
    params = parse_qs(api.calls[-1][3].decode())
    assert params['reduceOnly'] == ['true']
    assert params['callbackRate'] == ['0.5']
    assert ('activationPrice' in params) == activation
    assert not {'price', 'stopPrice', 'priceProtect', 'timeInForce'} & params.keys()
    assert 'ticker/24hr' in api.calls[1][1]


def test_conflicting_fields(monkeypatch: pytest.MonkeyPatch, wire: Mock) -> None:
    api = connect(monkeypatch, cash=False)
    auth = sign(wire)
    for cmd in (
        STOP + ' --full-position',
        STOP + ' --price 95',
        T + ' --order-type limit --full-position',
        T + ' --order-type market --full-position --reduce-only',
        T.replace('buy', 'sell') + ' --order-type market --full-position',
        TRAIL.replace('0.5', '5.1'),
        TRAIL.replace('0.5', '0.09'),
    ):
        assert run(PERP + cmd + auth) == 1
    assert run(PERP + STOP + ' --reduce-only' + auth) == 3
    assert run(CASH + STOP + auth) == 3
    assert not api.calls
    for cmd in (
        STOP.replace('102', '98'),
        STOP.replace('102', '102.01'),
        TRAIL + ' --activation-price 101',
    ):
        api.reply(CAT, REF)
        assert run(PERP + cmd + auth, '--check') == 1
        assert not api.queue
    wire.credentials.assert_not_called()


def test_check(monkeypatch: pytest.MonkeyPatch) -> None:
    async def check() -> None:
        async with create_exchange('aster') as ex:
            a = await ex.trade.place_trigger_order(
                address=USER,
                signer='0x' + '3' * 40,
                symbol=SYMBOL,
                side='buy',
                position_side='short',
                quantity='1',
                unit='base',
                trigger_type='mark',
                check=True,
                trigger_price='102',
                trigger_direction='up',
                order_type='market',
                price_protect=True,
            )
            b = await ex.trade.place_trailing_stop(
                address=USER,
                signer='0x' + '3' * 40,
                symbol=SYMBOL,
                side='buy',
                position_side='short',
                quantity='1',
                unit='base',
                trigger_type='mark',
                check=True,
                callback_pct='5',
            )
            assert a.final['triggerProtect'] == '0.02'
            assert b.final['referencePrice'] == '100'

    api = connect(monkeypatch, cash=False)
    api.reply(CAT, REF, CAT, REF)
    asyncio.run(check())
    assert len(api.calls) == 4
    assert all(not c[3] for c in api.calls)


def test_trigger_read_and_cancel(
    monkeypatch: pytest.MonkeyPatch, wire: Mock, capsys: pytest.CaptureFixture[str]
) -> None:
    api = connect(monkeypatch, cash=False)
    ref = ASSET + ' --order-id 100008' + sign(wire)
    api.reply(CAT, ACK | {'type': 'MARKET', 'status': 'PARTIALLY_FILLED', 'executedQty': '0.25'})
    assert run(PERP + 'trade get-order' + ref, '') == 0
    item = json.loads(capsys.readouterr().out)['data'][0]
    assert item['origType'] == 'STOP_MARKET'
    assert item['type'] == 'MARKET'
    assert item['executedQty'] == '0.25'
    api.reply(CAT, ACK | {'status': 'CANCELED'})
    assert run(PERP + 'trade cancel-order' + ASSET + ' --order-id 100008' + sign(wire)) == 0
    assert api.calls[-1][0] == 'DELETE'
    assert parse_qs(api.calls[-1][3].decode())['orderId'] == ['100008']
