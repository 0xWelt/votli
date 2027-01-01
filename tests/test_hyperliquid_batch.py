"""Native HyperCore batches, verified with ephemeral signers."""

import asyncio
import json
from typing import TYPE_CHECKING

import pytest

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
    SPOT,
    USER,
    signed,
)
from tests.helpers import run
from tests.rest_helpers import Wire


if TYPE_CHECKING:
    from unittest.mock import Mock

    from votli.core.values import Row

SECOND = '0x' + 'b' * 32
AUTH = f' --address {USER} --nonce {NOW} --expires-after {EXPIRES}'


@pytest.fixture
def api(monkeypatch: pytest.MonkeyPatch) -> Wire:
    return Wire(monkeypatch, 'hyperliquid', 'api.hyperliquid.xyz')


def base(cash: bool, op: str) -> str:
    return (
        (CASH if cash else PERP)
        + 'trade '
        + op
        + AUTH
        + (' --symbol @107 --asset-id 10107' if cash else ' --symbol BTC --asset-id 0')
    )


def opened(cash: bool, second: bool = False) -> Row:
    item = ORDER | {
        'coin': '@107' if cash else 'BTC',
        'oid': 2 if second else 1,
        'cloid': SECOND if second else CLIENT,
        'sz': '1',
    }
    return {'status': 'order', 'order': {'order': item, 'status': 'open', 'statusTimestamp': NOW}}


def answer(kind: str, states: object) -> Row:
    return {'status': 'ok', 'response': {'type': kind, 'data': {'statuses': states}}}


@pytest.mark.parametrize('cash', [True, False])
@pytest.mark.parametrize('clients', [True, False])
@pytest.mark.parametrize(
    ('states', 'code'),
    [
        (['success', 'success'], 0),
        (['success', {'error': 'private'}], 5),
        ([{'error': 'private'}], 4),
        (['success'], 6),
        (['success', None], 6),
    ],
)
def test_cancel(
    api: Wire,
    wire: Mock,
    capsys: pytest.CaptureFixture[str],
    states: list[object],
    code: int,
    *,
    cash: bool,
    clients: bool,
) -> None:
    asset = 10107 if cash else 0
    cmd = base(cash, 'cancel-order') + (
        f' --client-ids {CLIENT} {SECOND}' if clients else ' --order-ids 1 2'
    )
    intent: Row = {
        'type': 'cancelByCloid' if clients else 'cancel',
        'cancels': (
            [{'asset': asset, 'cloid': k} for k in (CLIENT, SECOND)]
            if clients
            else [{'a': asset, 'o': v} for v in (1, 2)]
        ),
    }
    assert run(cmd, '') == 0
    assert json.loads(capsys.readouterr().out)['payload']['action'] == intent
    assert not api.calls
    signed(wire, intent)
    api.reply(
        SPOT if cash else META, opened(cash), opened(cash, True), ROLE, answer('cancel', states)
    )
    assert run(cmd) == code
    result = json.loads(capsys.readouterr().out)
    assert 'private' not in str(result)
    assert len(result['lookups']) == 2
    assert [api.body(i)['type'] for i in (1, 2, 3)] == ['orderStatus', 'orderStatus', 'userRole']
    assert api.body()['action'] == intent
    assert len(api.calls) == 5
    if code == 5:
        assert [s['status'] for s in result['results']] == ['accepted', 'rejected']


def test_cancel_guards(api: Wire, wire: Mock) -> None:
    cmd = base(False, 'cancel-order')
    for invalid in (
        ' --order-ids 1 1',
        ' --order-ids 1 2 --client-id ' + CLIENT,
        ' --order-ids 1 18446744073709551616',
        ' --client-ids ' + SECOND + ' ' + SECOND.lower(),
    ):
        with pytest.raises(SystemExit):
            run(cmd + invalid)
    assert not api.calls
    api.reply(META, opened(False), opened(True, True))
    assert run(cmd + ' --order-ids 1 2') == 1
    wire.credentials.assert_not_called()
    assert not api.queue


def test_python_cancel(api: Wire) -> None:
    async def invoke() -> None:
        async with create_exchange('hyperliquid', product='spot') as ex:
            result = await ex.trade.cancel_order(
                symbol='@107', asset_id=10107, address=USER, order_ids=('1', '2'), check=True
            )
            assert result.final['instrumentChecked'] is True

    api.reply(SPOT)
    asyncio.run(invoke())
    assert len(api.calls) == 1


ENTRIES = (
    f' --side buy --unit base --time-in-force gtc --order 100.10 1.3 {CLIENT} --order 99 2 {SECOND}'
)
FIRST = {'filled': {'oid': 10, 'totalSz': '1.3', 'avgPx': '100', 'cloid': CLIENT}}
LAST = {'resting': {'oid': 11, 'cloid': SECOND}}


def order_action(asset: int, *, ioc: bool = False) -> Row:
    from hyperliquid.utils.signing import order_request_to_order_wire, order_wires_to_order_action
    from hyperliquid.utils.types import Cloid

    return dict(
        order_wires_to_order_action(
            [
                order_request_to_order_wire(
                    {
                        'coin': 'BTC',
                        'is_buy': True,
                        'sz': size,
                        'limit_px': price,
                        'order_type': {'limit': {'tif': 'Ioc' if ioc else 'Gtc'}},
                        'reduce_only': False,
                        'cloid': Cloid.from_str(client),
                    },
                    asset,
                )
                for price, size, client in ((100.1, 1.3, CLIENT), (99.0, 2.0, SECOND))
            ]
        )
    )


@pytest.mark.parametrize('cash', [True, False])
@pytest.mark.parametrize(
    ('states', 'code'),
    [
        ([FIRST, LAST], 0),
        ([FIRST, {'error': 'private'}], 5),
        ([{'error': 'private'}], 4),
        ([FIRST], 6),
        ([FIRST, {'resting': {'oid': 10}}], 6),
        ([LAST, FIRST], 6),
        ([{'filled': {'oid': 10, 'totalSz': '0.1', 'avgPx': '100'}}, LAST], 5),
        ([{'filled': {'oid': 10, 'totalSz': '2', 'avgPx': '100'}}, LAST], 6),
        ([FIRST, {'filled': {'oid': 11, 'totalSz': '2', 'avgPx': '100'}}], 6),
    ],
)
def test_place(
    api: Wire,
    wire: Mock,
    capsys: pytest.CaptureFixture[str],
    states: list[object],
    code: int,
    *,
    cash: bool,
) -> None:
    cmd = base(cash, 'place-batch-orders') + ENTRIES
    native = order_action(10107 if cash else 0)
    assert run(cmd, '') == 0
    assert json.loads(capsys.readouterr().out)['payload']['action'] == native
    assert not api.calls
    signed(wire, native)
    api.reply(SPOT if cash else META, [], ROLE, answer('order', states))
    assert run(cmd) == code
    data = json.loads(capsys.readouterr().out)
    assert len(data['lookups']) == 2
    assert 'private' not in str(data)
    assert api.body()['action'] == native
    assert len(api.calls) == 4
    assert sum(c[1].endswith('/exchange') for c in api.calls) == 1
    if not code:
        assert [r['orderId'] for r in data['results']] == ['10', '11']


def test_place_scope(api: Wire, wire: Mock) -> None:
    cmd = base(True, 'place-batch-orders') + ENTRIES
    assert run(cmd + ' --reduce-only') == 3
    assert run(cmd.replace(SECOND, CLIENT)) == 1
    assert not api.calls
    api.reply(SPOT)
    assert run(cmd.replace('1.3 ', '1.333 '), '--check') == 1
    api.reply(SPOT, [ORDER | {'sz': '1'}])
    assert run(cmd) == 1
    cmd = base(False, 'place-batch-orders') + ENTRIES + ' --reduce-only'
    api.reply(
        META,
        [],
        {
            'assetPositions': [
                {
                    'position': {
                        'coin': 'BTC',
                        'szi': '-3',
                        'leverage': {'type': 'cross', 'value': 5},
                    }
                }
            ]
        },
    )
    assert run(cmd) == 1
    assert not api.queue
    wire.credentials.assert_not_called()


def test_python_place_batch(api: Wire) -> None:
    async def invoke() -> None:
        async with create_exchange('hyperliquid', product='usdc_perpetual') as ex:
            result = await ex.trade.place_batch_orders(
                symbol='BTC',
                address=USER,
                asset_id=0,
                side='sell',
                unit='base',
                order=(('120', '1'), ('110', '1.1')),
                check=True,
            )
            assert result.final['instrumentChecked'] is True

    api.reply(META)
    asyncio.run(invoke())
    assert len(api.calls) == 1


def test_ioc_no_rest(api: Wire, wire: Mock) -> None:
    cmd = base(False, 'place-batch-orders') + ENTRIES.replace('gtc', 'ioc')
    signed(wire, order_action(0, ioc=True))
    api.reply(META, [], ROLE, answer('order', [FIRST, LAST]))
    assert run(cmd) == 6
    assert len(api.calls) == 4


FRESH = '0x' + 'c' * 32
OTHER = '0x' + 'd' * 32
MISS = {'status': 'unknownOid'}
DEFAULT = {'status': 'ok', 'response': {'type': 'default'}}
EDIT = f' --side sell --unit base --order-id 1 --quantity 0.8 --price 12 --new-client-id {FRESH}'


def state(cash: bool, oid: int = 1, status: str = 'open', **values: object) -> Row:
    item = (
        ORDER
        | {
            'coin': '@107' if cash else 'BTC',
            'oid': oid,
            'cloid': {1: CLIENT, 2: SECOND, 3: FRESH, 4: OTHER}[oid],
            'sz': '1' if oid < 3 else '0.8',
            'origSz': '2.0' if oid < 3 else '0.8',
            'limitPx': '10' if oid < 3 else '12',
            'children': [],
            'isTrigger': False,
            'isPositionTpsl': False,
            'orderType': 'Limit',
            'tif': 'Alo',
        }
        | values
    )
    return {'status': 'order', 'order': {'order': item, 'status': status, 'statusTimestamp': NOW}}


@pytest.mark.parametrize('cash', [True, False])
@pytest.mark.parametrize('client', [True, False])
def test_amend(
    api: Wire, wire: Mock, capsys: pytest.CaptureFixture[str], *, cash: bool, client: bool
) -> None:
    cmd = base(cash, 'amend-order') + EDIT
    if client:
        cmd = cmd.replace('--order-id 1', '--client-id ' + CLIENT)
    intent: Row = {
        'type': 'modify',
        'oid': CLIENT if client else 1,
        'order': {
            'a': 10107 if cash else 0,
            'b': False,
            'p': '12',
            's': '0.8',
            'r': False,
            't': {'limit': {'tif': 'Alo'}},
            'c': FRESH,
        },
    }
    assert run(cmd, '') == 0
    plan = json.loads(capsys.readouterr().out)
    assert plan['payload']['action'] == intent
    assert plan['quantityMeaning'] == 'remaining'
    assert not api.calls
    signed(wire, intent)
    api.reply(
        SPOT if cash else META,
        state(cash),
        MISS,
        ROLE,
        DEFAULT,
        state(cash, 1, 'canceled'),
        state(cash, 3),
    )
    assert run(cmd) == 0
    result = json.loads(capsys.readouterr().out)
    assert result['previousOrderId'] == '1'
    assert result['orderId'] == '3'
    assert result['originalStatus'] == 'canceled'
    assert result['remaining'] == '0.8'
    assert [api.body(i)['oid'] for i in (1, 2, 5, 6)] == [intent['oid'], FRESH] * 2
    assert api.body(4)['action'] == intent
    assert len(api.calls) == 7


@pytest.mark.parametrize('cash', [True, False])
def test_batch_amend(
    api: Wire, wire: Mock, capsys: pytest.CaptureFixture[str], *, cash: bool
) -> None:
    cmd = (
        base(cash, 'amend-batch-orders')
        + f' --side sell --unit base --order 1 12 0.8 {FRESH} --order 2 13 2 {OTHER}'
    )
    assert run(cmd.replace(OTHER, FRESH), '') == 1
    assert run(cmd.replace('2 13', '1 13'), '') == 1
    capsys.readouterr()
    assert run(cmd, '') == 0
    intent = json.loads(capsys.readouterr().out)['payload']['action']
    assert set(intent) == {'type', 'modifies'}
    assert intent['type'] == 'batchModify'
    assert [i['oid'] for i in intent['modifies']] == [1, 2]
    assert [i['order']['c'] for i in intent['modifies']] == [FRESH, OTHER]
    signed(wire, intent)
    api.reply(
        SPOT if cash else META,
        state(cash),
        MISS,
        state(cash, 2),
        MISS,
        ROLE,
        answer('order', [{'resting': {'oid': 3, 'cloid': FRESH}}, {'error': 'private'}]),
        state(cash, 1, 'canceled'),
        state(cash, 3),
        state(cash, 2),
        MISS,
    )
    assert run(cmd) == 5
    result = json.loads(capsys.readouterr().out)
    assert [r['status'] for r in result['results']] == ['accepted', 'rejected']
    assert len(result['lookups']) == 2
    assert 'private' not in str(result)
    assert sum(c[1].endswith('/exchange') for c in api.calls) == 1
    assert not api.queue


@pytest.mark.parametrize(
    ('reply', 'old', 'new', 'code'),
    [
        (DEFAULT, state(False), state(False, 3), 6),
        (DEFAULT, state(False, 1, 'canceled'), MISS, 6),
        (DEFAULT, state(False, 1, 'canceled'), state(False, 3, limitPx='13'), 6),
        (DEFAULT, state(False, 1, 'canceled'), state(False, 3, cloid=OTHER), 6),
        (DEFAULT, state(False, 1, 'canceled'), state(False, 3, sz='0.5'), 5),
        (DEFAULT, state(False, 1, 'canceled', sz='0.8'), state(False, 3), 5),
        (DEFAULT, state(False, 1, 'canceled'), state(False, 3, 'filled', sz='0'), 0),
        (answer('order', [None]), state(False, 1, 'canceled'), state(False, 3), 6),
        (
            answer('order', [{'resting': {'oid': 4}}]),
            state(False, 1, 'canceled'),
            state(False, 3),
            6,
        ),
        (answer('order', [{'error': 'unavailable'}]), state(False, 1, 'canceled'), MISS, 4),
    ],
)
def test_amend_reconcile(
    api: Wire,
    wire: Mock,
    capsys: pytest.CaptureFixture[str],
    reply: Row,
    old: Row,
    new: Row,
    code: int,
) -> None:
    cmd = base(False, 'amend-order') + EDIT
    assert run(cmd, '') == 0
    signed(wire, json.loads(capsys.readouterr().out)['payload']['action'])
    api.reply(META, state(False), MISS, ROLE, reply, old, new)
    assert run(cmd) == code
    assert sum(c[1].endswith('/exchange') for c in api.calls) == 1
    assert 'lookups' in json.loads(capsys.readouterr().out)


def test_amend_scope(api: Wire, wire: Mock) -> None:
    cmd = base(False, 'amend-order') + EDIT
    for invalid in (
        state(False, isTrigger=True),
        state(False, children=[{}]),
        state(False, reduceOnly=True),
        state(False, side='B'),
        state(False, 1, 'filled'),
    ):
        api.reply(META, invalid)
        assert run(cmd) == 1
        assert not api.queue
    api.reply(META, state(False), state(False, 3))
    assert run(cmd) == 1
    assert run(base(True, 'amend-order') + EDIT + ' --reduce-only') == 3
    assert not api.queue
    wire.credentials.assert_not_called()


def test_python_amend(api: Wire) -> None:
    async def invoke() -> None:
        async with create_exchange('hyperliquid', product='spot') as ex:
            result = await ex.trade.amend_order(
                address=USER,
                symbol='@107',
                asset_id=10107,
                order_id='1',
                quantity='0.8',
                price='12',
                side='sell',
                unit='base',
                new_client_id=FRESH,
                check=True,
            )
            assert result.final['instrumentChecked'] is True
            assert result.final['alwaysPlace'] is False

    api.reply(SPOT)
    asyncio.run(invoke())
    assert len(api.calls) == 1


def test_replacement_reserves_other_limits(api: Wire, wire: Mock) -> None:
    cmd = base(False, 'amend-order') + EDIT + ' --reduce-only'
    position = {'coin': 'BTC', 'szi': '1.1', 'leverage': {'type': 'cross', 'value': 3}}
    api.reply(
        META,
        state(False, reduceOnly=True),
        MISS,
        [ORDER | {'coin': 'BTC', 'sz': '0.4'}],
        {'assetPositions': [{'position': position}]},
    )
    assert run(cmd) == 1
    assert not api.queue
    wire.credentials.assert_not_called()
