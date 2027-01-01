"""Synthetic Indexer identity fixtures with fixed native order and subaccount IDs."""

import asyncio
import json
from typing import TYPE_CHECKING

import pytest

from votli import create_exchange
from votli.core import transport

from tests.helpers import run
from tests.test_dydx import ASSET, DATE, META, PREFIX, SYMBOL, connect


if TYPE_CHECKING:
    from votli.core.values import Row

    from tests.rest_helpers import Wire


ADDRESS = 'dydx1zgfpyysjzgfpyysjzgfpyysjzgfpyysjeqlrew'
SCOPE = ' --address ' + ADDRESS + ' --subaccount 3'
UID = '11ff1288-d254-5391-a908-4264583d5db1'
OID = '4addce5b-98ff-5078-9793-8148fb621dd4'
ORDER: Row = {
    'id': OID,
    'subaccountId': UID,
    'subaccountNumber': 3,
    'ticker': SYMBOL,
    'side': 'SELL',
    'clientId': '7',
    'orderFlags': '32',
    'clobPairId': '0',
    'size': '0.005',
    'totalFilled': '0.002',
    'status': 'OPEN',
    'type': 'LIMIT',
}
FILL: Row = {
    'id': 'trade1',
    'subaccountNumber': 3,
    'market': SYMBOL,
    'marketType': 'PERPETUAL',
    'side': 'BUY',
    'fee': '0.0001',
    'size': '1',
    'price': '12.2',
    'createdAt': DATE,
}
POS: Row = {
    'market': SYMBOL,
    'subaccountNumber': 3,
    'side': 'SHORT',
    'size': '-1',
    'status': 'OPEN',
}
ACCOUNT: Row = {
    'address': ADDRESS,
    'subaccountNumber': 3,
    'equity': '10.01',
    'freeCollateral': '-1.2',
    'assetPositions': {'USDC': {'subaccountNumber': 3, 'symbol': 'USDC', 'size': '100'}},
    'openPerpetualPositions': {SYMBOL: POS},
    'updatedAtHeight': '12345',
}
LOOKUP = PREFIX + 'trade get-order' + ASSET + SCOPE


@pytest.fixture
def api(monkeypatch: pytest.MonkeyPatch) -> Wire:
    return connect(monkeypatch)


def test_subaccount(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    api.reply({'subaccount': ACCOUNT}, META, {'subaccount': ACCOUNT})
    assert run(PREFIX + 'account get-balance' + SCOPE, '') == 0
    result = json.loads(capsys.readouterr().out)
    assert result['freeCollateral'] == '-1.2'
    assert result['subaccountNumber'] == 3
    assert api.calls[0][1].endswith('/addresses/' + ADDRESS + '/subaccountNumber/3')
    assert run(PREFIX + 'account get-positions' + SCOPE + ASSET, '') == 0
    assert json.loads(capsys.readouterr().out)['data'][0]['size'] == '-1'


@pytest.mark.parametrize(
    'change',
    [
        {'address': 'other'},
        {'subaccountNumber': 4},
        {'openPerpetualPositions': {SYMBOL: POS | {'market': 'ETH-USD'}}},
    ],
)
def test_wrong_subaccount(api: Wire, change: Row) -> None:
    api.reply(META, {'subaccount': ACCOUNT | change})
    assert run(PREFIX + 'account get-positions' + SCOPE + ASSET, '') == 1


def test_native_and_uuid_match(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    api.reply(META, ORDER, META, ORDER, META, transport.Response(404, b'{"errors":[]}'))
    assert run(LOOKUP + ' --order-id ' + OID, '') == 0
    assert json.loads(capsys.readouterr().out)['data'][0]['clientId'] == 7

    async def read() -> None:
        async with create_exchange('dydx', product='usdc_perpetual') as ex:
            result = await ex.trade.get_order(
                symbol=SYMBOL, address=ADDRESS, subaccount=3, client_id=7, order_flags=32
            )
            assert result.final['orderId'] == OID

    asyncio.run(read())
    assert api.calls[1][1] == api.calls[3][1]
    assert api.calls[1][1].endswith('/orders/' + OID)
    assert run(LOOKUP + ' --order-id ' + OID, '') == 6
    assert json.loads(capsys.readouterr().out)['status'] == 'unknown'


@pytest.mark.parametrize(
    'change',
    [
        {'ticker': 'ETH-USD'},
        {'id': UID},
        {'subaccountId': OID},
        {'clientId': '8'},
        {'orderFlags': 0},
        {'clobPairId': '1'},
        {'totalFilled': '10'},
        {'subaccountNumber': 2},
    ],
)
def test_inconsistent_order(api: Wire, change: Row) -> None:
    api.reply(META, ORDER | change)
    assert run(LOOKUP + ' --order-id ' + OID, '') == 1


@pytest.mark.parametrize(
    'flags',
    [
        '--order-id bad',
        '--client-id 7',
        '--client-id 4294967296 --order-flags 0',
        '--order-id ' + OID + ' --client-id 1',
    ],
)
def test_bad_reference(api: Wire, flags: str) -> None:
    with pytest.raises(SystemExit) as exc:
        run(LOOKUP + ' ' + flags, '')
    assert exc.value.code == 2
    assert not api.calls


def test_bad_address(api: Wire) -> None:
    with pytest.raises(SystemExit) as exc:
        run(PREFIX + 'account get-balance' + SCOPE.replace('qlrew', 'qlrez'), '')
    assert exc.value.code == 2
    assert not api.calls


def test_indexed_lists(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    api.reply(
        META,
        [ORDER | {'status': 'BEST_EFFORT_OPENED'}],
        META,
        {'fills': [FILL]},
        META,
        {'fills': [FILL, FILL]},
    )
    assert (
        run(PREFIX + 'trade get-open-orders' + ASSET + SCOPE + ' --state BEST_EFFORT_OPENED', '')
        == 0
    )
    assert json.loads(capsys.readouterr().out)['data'][0]['nativeStatus'] == 'BEST_EFFORT_OPENED'
    assert api.params()['ticker'] == [SYMBOL]
    assert api.params()['address'] == [ADDRESS]
    assert api.params()['subaccountNumber'] == ['3']
    assert run(PREFIX + 'trade get-fills' + ASSET + SCOPE + ' --limit 1', '') == 0
    assert json.loads(capsys.readouterr().out)['possiblyTruncated']
    assert run(PREFIX + 'trade get-fills' + ASSET + SCOPE, '') == 1
