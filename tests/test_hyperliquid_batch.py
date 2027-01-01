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
