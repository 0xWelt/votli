"""Synthetic Indexer identity fixtures with fixed native order and subaccount IDs."""

import asyncio
import json
from typing import TYPE_CHECKING

import pytest

from votli import create_exchange
from votli.core import transport

from tests.fixtures.dydx import ADDRESS, ASSET, DATE, META, PREFIX, SYMBOL, connect
from tests.helpers import run


if TYPE_CHECKING:
    from votli.core.values import Row

    from tests.rest_helpers import Wire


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


FILL_PAGE = PREFIX + 'trade get-fill-history' + ASSET + SCOPE
BOUNDS = f' --created-before-or-at {DATE} --created-before-or-at-height 80'
ROW = FILL | {'type': 'LIMIT', 'liquidity': 'TAKER', 'createdAtHeight': '80', 'orderId': OID}
PAGE = {'offset': 0, 'pageSize': 100, 'totalResults': 1, 'fills': [ROW]}


def test_indexer_fill_page(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    api.reply(META, PAGE | {'offset': 1, 'pageSize': 1, 'totalResults': 3})
    assert run(FILL_PAGE + BOUNDS + ' --page 2 --limit 1', '') == 0
    assert api.calls[1][1].split('?')[0] == 'https://indexer.dydx.trade/v4/fills'
    assert api.params() == {
        'address': [ADDRESS],
        'subaccountNumber': ['3'],
        'market': [SYMBOL],
        'marketType': ['PERPETUAL'],
        'limit': ['1'],
        'page': ['2'],
        'createdBeforeOrAt': [DATE],
        'createdBeforeOrAtHeight': ['80'],
    }
    result = json.loads(capsys.readouterr().out)
    assert result['indexerLagPossible']
    assert result['hasMore']
    assert result['clobPairId'] == 0
    assert result['data'][0]['tradeId'] == 'trade1'
    assert result['data'][0]['createdAtHeight'] == 80
    assert result['data'][0]['createdAt'] == DATE


def test_empty_fill_history(api: Wire) -> None:
    api.reply(META, PAGE | {'fills': [], 'totalResults': 0})

    async def check() -> None:
        async with create_exchange('dydx', product='usdc_perpetual') as client:
            report = await client.trade.get_fill_history(
                symbol=SYMBOL, address=ADDRESS, subaccount=3
            )
            assert report.final['count'] == 0
            assert not report.final['hasMore']

    asyncio.run(check())


@pytest.mark.parametrize(
    'change',
    [
        {'address': 'other'},
        {'subaccountId': 'other'},
        {'subaccountNumber': 2},
        {'market': 'ETH-USD'},
        {'marketType': 'SPOT'},
        {'clobPairId': '1'},
        {'createdAtHeight': '81'},
        {'createdAt': DATE.replace('.123Z', '.123001Z')},
        {'liquidity': 'unknown'},
        {'type': None},
    ],
)
def test_mismatched_fill_history(api: Wire, change: Row) -> None:
    api.reply(META, PAGE | {'fills': [ROW | change]})
    assert run(FILL_PAGE + BOUNDS, '') == 1


@pytest.mark.parametrize(
    'change',
    [
        {'totalResults': 2, 'fills': [ROW, ROW]},
        {'pageSize': 20},
        {'offset': 1},
        {'totalResults': 2},
        {'offset': None},
    ],
)
def test_missing_or_duplicate_fills(api: Wire, change: Row) -> None:
    api.reply(META, PAGE | change)
    assert run(FILL_PAGE, '') == 1


@pytest.mark.parametrize(
    'extra',
    [
        ' --created-before-or-at 2026-01-01',
        ' --created-before-or-at-height -1',
        ' --limit 1000 --page 27',
        ' --page 0',
    ],
)
def test_bad_fill_page_args(api: Wire, extra: str) -> None:
    with pytest.raises(SystemExit) as exc:
        run(FILL_PAGE + extra, '')
    assert exc.value.code == 2
    assert not api.calls


POSITION_HISTORY = PREFIX + 'account get-position-history' + ASSET + SCOPE
CLOSED = POS | {
    'createdAt': DATE,
    'createdAtHeight': '80',
    'closedAt': '2026-12-31T00:00:00Z',
    'status': 'CLOSED',
    'size': '0',
    'maxSize': '1',
    'sumOpen': '1',
    'sumClose': '1',
    'entryPrice': '20',
    'exitPrice': '21',
    'realizedPnl': '-1',
    'unrealizedPnl': '0',
    'netFunding': '-0.02',
}


def test_indexer_position_history(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    api.reply(META, {'positions': [CLOSED, CLOSED | {'market': 'ETH-USD'}]})
    assert run(POSITION_HISTORY + BOUNDS + ' --status CLOSED --limit 2', '') == 0
    assert api.calls[-1][1].split('?')[0].endswith('/v4/perpetualPositions')
    assert api.params() == {
        'address': [ADDRESS],
        'subaccountNumber': ['3'],
        'status': ['CLOSED'],
        'createdBeforeOrAt': [DATE],
        'createdBeforeOrAtHeight': ['80'],
        'limit': ['2'],
    }
    page = json.loads(capsys.readouterr().out)
    assert page['count'] == 1
    assert page['accountCount'] == 2
    assert page['possiblyTruncated']
    assert page['indexerLagPossible']
    (record,) = page['data']
    assert record['createdAt'] == DATE
    assert record['closedAt'] == CLOSED['closedAt']
    assert record['nativeStatus'] == 'CLOSED'
    assert record['netFunding'] == '-0.02'
    assert record['realizedPnl'] == '-1'


def test_position_status_coverage(api: Wire) -> None:
    opened = CLOSED | POS | {'closedAt': None, 'exitPrice': None, 'sumClose': '0'}
    api.reply(META, {'positions': [opened, CLOSED | {'status': 'LIQUIDATED'}]})

    async def check() -> None:
        async with create_exchange('dydx', product='usdc_perpetual') as session:
            result = await session.account.get_position_history(
                symbol=SYMBOL, address=ADDRESS, subaccount=3
            )
            assert result.final['count'] == 2
            assert not result.final['possiblyTruncated']

    asyncio.run(check())
    assert 'status' not in api.params()


@pytest.mark.parametrize(
    'change',
    [
        {'address': 'wrong'},
        {'subaccountNumber': 2},
        {'clobPairId': 99},
        {'side': 'BOTH'},
        {'createdAtHeight': 81},
        {'closedAt': '2026-12-29T23:59:59Z'},
        {'status': 'OPEN'},
        {'netFunding': 'nan'},
        {'createdAt': None},
    ],
)
def test_bad_position_record(api: Wire, change: Row) -> None:
    api.reply(META, {'positions': [CLOSED | change]})
    assert run(POSITION_HISTORY + BOUNDS + ' --status CLOSED', '') == 1


def test_malformed_position_page(api: Wire) -> None:
    api.reply(
        META, {'positions': [CLOSED, CLOSED]}, META, {'positions': [CLOSED | {'status': 'OPEN'}]}
    )
    assert run(POSITION_HISTORY + ' --limit 1', '') == 1
    assert run(POSITION_HISTORY, '') == 1
