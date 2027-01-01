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
