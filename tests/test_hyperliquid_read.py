"""Use a synthetic, explicit trading address throughout. No wallet or secret input."""

import asyncio
import json
from typing import TYPE_CHECKING

import pytest

from votli import create_exchange

from tests.fixtures.hyperliquid import (
    ARG,
    BAL,
    CASH,
    CLIENT,
    FILL,
    META,
    ORDER,
    PERP,
    SPOT,
    STATE,
    USER,
)
from tests.helpers import run
from tests.rest_helpers import Wire


if TYPE_CHECKING:
    from pathlib import Path
    from unittest.mock import Mock

POS = {
    'coin': 'BTC',
    'szi': '-1.50',
    'unrealizedPnl': '0',
    'leverage': {'type': 'cross', 'value': 10},
}


@pytest.fixture
def api(monkeypatch: pytest.MonkeyPatch) -> Wire:
    return Wire(monkeypatch, 'hyperliquid', 'api.hyperliquid.xyz')


def test_balances(api: Wire, capsys: pytest.CaptureFixture[str], wire: Mock) -> None:
    margin = {
        'accountValue': '-1.02',
        'totalMarginUsed': '2',
        'totalNtlPos': '8',
        'totalRawUsd': '1',
    }
    api.reply(
        {'balances': [BAL, {'coin': '+1230', 'total': '1'}]},
        {'marginSummary': margin, 'withdrawable': '7'},
    )
    assert run(CASH + 'account get-balance' + ARG, '') == 0
    assert json.loads(capsys.readouterr().out)['data'] == [BAL]
    assert api.body() == {'type': 'spotClearinghouseState', 'user': USER}
    assert run(PERP + 'account get-balance' + ARG, '') == 0
    data = json.loads(capsys.readouterr().out)
    assert data['scope'] == 'perpetual_margin'
    assert data['data'] == margin
    assert 'warning' in data
    assert api.body() == {'type': 'clearinghouseState', 'user': USER}
    wire.credentials.assert_not_called()


def test_position(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    api.reply(META, {'assetPositions': [{'position': POS}, {'position': {'coin': 'ETH'}}]})
    assert run(PERP + 'account get-positions --symbol BTC' + ARG, '') == 0
    assert json.loads(capsys.readouterr().out)['data'] == [POS]
    assert run(CASH + 'account get-positions --symbol @107' + ARG, '') == 3
    assert len(api.calls) == 2


@pytest.mark.parametrize(('flag', 'value'), [('order-id', 9384), ('client-id', CLIENT)])
def test_order(api: Wire, capsys: pytest.CaptureFixture[str], flag: str, value: str | int) -> None:
    api.reply(SPOT, STATE, SPOT, {'status': 'unknownOid'})
    command = CASH + 'trade get-order --symbol @107' + ARG + f' --{flag} {value}'
    assert run(command, '') == 0
    result = json.loads(capsys.readouterr().out)
    assert result['order']['orderId'] == '9384'
    assert result['order']['clientId'] == CLIENT
    assert result['nativeStatus'] == 'filled'
    assert api.body() == {'type': 'orderStatus', 'user': USER, 'oid': value}
    assert run(command, '') == 6
    result = json.loads(capsys.readouterr().out)
    assert result['status'] == 'unknown'
    assert not result['ok']
    assert len(api.calls) == 4


@pytest.mark.parametrize(
    'args',
    [
        '',
        ' --order-id 1 --client-id ' + CLIENT,
        ' --client-id 123',
        ' --order-id 18446744073709551616',
    ],
)
def test_id_rules(api: Wire, args: str) -> None:
    with pytest.raises(SystemExit) as exc:
        run(PERP + 'trade get-order --symbol BTC' + ARG + args, '')
    assert exc.value.code == 2
    assert not api.calls


def test_python_client_lookup(api: Wire) -> None:
    api.reply(SPOT, STATE)

    async def read() -> None:
        async with create_exchange('hyperliquid', product='spot') as session:
            res = await session.trade.get_order(symbol='@107', address=USER, client_id=CLIENT)
            assert res.final['nativeStatus'] == 'filled'

    asyncio.run(read())


def test_order_history(api: Wire, capsys: pytest.CaptureFixture[str], wire: Mock) -> None:
    target = {
        'order': ORDER | {'isTrigger': True},
        'status': 'triggered',
        'statusTimestamp': 1777777777888,
    }
    api.reply(SPOT, [{'order': {'coin': 'BTC'}}, target, {'order': {'coin': '#12'}}])
    assert run(CASH + 'trade get-order-history --symbol @107' + ARG, '') == 0
    data = json.loads(capsys.readouterr().out)
    assert api.body() == {'type': 'historicalOrders', 'user': USER}
    assert (data['instId'], data['assetId'], data['address']) == ('@107', 10107, USER)
    assert data['source'] == 'historicalOrders'
    assert data['accountCount'] == 3
    assert data['count'] == 1
    assert not data['possiblyTruncated']
    (item,) = data['data']
    assert (item['orderId'], item['clientId'], item['nativeStatus']) == (
        '9384',
        CLIENT,
        'triggered',
    )
    assert item['isTrigger']
    assert item['statusTimestamp'] == 1777777777888
    wire.credentials.assert_not_called()


def test_perpetual_order_archive(api: Wire, tmp_path: Path) -> None:
    api.reply(
        META,
        [{'order': ORDER | {'coin': 'BTC'}, 'status': 'open', 'statusTimestamp': 1777777777888}],
    )

    async def read() -> dict[str, object]:
        async with create_exchange('hyperliquid', product='usdc_perpetual') as session:
            res = await session.trade.get_order_history(
                symbol='BTC', address=USER, export_dir=str(tmp_path)
            )
            return res.final

    result = asyncio.run(read())
    assert 'data' not in result
    (file,) = tmp_path.glob('vt-*.json')
    assert result['file'] == str(file)
    saved = json.loads(file.read_text())
    assert (saved['product'], saved['assetId'], saved['kind']) == ('usdc_perpetual', 0, 'orders')
    assert saved['data'][0]['nativeStatus'] == 'open'


@pytest.mark.parametrize('count', [0, 2000])
def test_order_window_precedes_coin_filter(
    api: Wire, capsys: pytest.CaptureFixture[str], count: int
) -> None:
    api.reply(META, [{'order': {'coin': '@107', 'oid': oid}} for oid in range(count)])
    assert run(PERP + 'trade get-order-history --symbol BTC' + ARG, '') == 0
    data = json.loads(capsys.readouterr().out)
    assert data['data'] == []
    assert data['accountWindow'] == 2000
    assert data['possiblyTruncated'] == (count == 2000)


@pytest.mark.parametrize(
    'change',
    [
        {'user': '0x' + '3' * 40},
        {'order': ORDER | {'asset': 0}},
        {'status': None},
        {'statusTimestamp': 1777777777776},
        {'order': {}},
    ],
)
def test_invalid_order_archive(api: Wire, change: dict[str, object]) -> None:
    item = {'order': ORDER, 'status': 'filled', 'statusTimestamp': 1777777777888}
    api.reply(SPOT, [item | change])
    assert run(CASH + 'trade get-order-history --symbol @107' + ARG, '') == 1


def test_order_history_rejects_wrong_market_and_repeats(api: Wire) -> None:
    api.reply(META, SPOT, [STATE['order']] * 2, SPOT, [STATE['order']] * 2001)
    command = 'trade get-order-history --symbol @107' + ARG
    assert run(PERP + command, '') == 1
    assert len(api.calls) == 1
    assert run(CASH + command, '') == 1
    assert run(CASH + command, '') == 1
    assert len(api.calls) == 5


def test_order_lists_and_fills(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    api.reply(
        SPOT,
        [ORDER, ORDER | {'coin': 'BTC'}],
        META,
        [FILL, FILL | {'tid': 21}, FILL | {'coin': '@107'}],
    )
    assert run(CASH + 'trade get-open-orders --symbol @107' + ARG, '') == 0
    assert len(json.loads(capsys.readouterr().out)['data']) == 1
    assert run(PERP + 'trade get-fills --symbol BTC --limit 1' + ARG, '') == 0
    result = json.loads(capsys.readouterr().out)
    assert result['truncated']
    assert [i['fee'] for i in result['data']] == ['-0.001']
    assert api.body() == {'type': 'userFills', 'user': USER, 'aggregateByTime': False}


@pytest.mark.parametrize(
    ('command', 'data'),
    [
        ('get-fills', [FILL, FILL]),
        ('get-open-orders', [ORDER | {'coin': 'BTC'}] * 2),
        ('get-order --order-id 9384', STATE),
        (
            'get-order --order-id 2',
            {'status': 'order', 'order': {'order': ORDER | {'coin': 'BTC'}}},
        ),
        (
            'get-order --client-id 0x' + '1' * 32,
            {'status': 'order', 'order': {'order': ORDER | {'coin': 'BTC'}}},
        ),
    ],
)
def test_mismatch(api: Wire, command: str, data: object) -> None:
    api.reply(META, data)
    assert run(PERP + 'trade ' + command + ' --symbol BTC' + ARG, '') == 1
    assert len(api.calls) == 2


@pytest.mark.parametrize(
    'change', [{'reduceOnly': 'false'}, {'origSz': '0'}, {'sz': '2.05'}, {'oid': True}]
)
def test_invalid_order_flags_or_sizes(api: Wire, change: dict[str, object]) -> None:
    api.reply(SPOT, [ORDER | change])
    assert run(CASH + 'trade get-open-orders --symbol @107' + ARG, '') == 1


@pytest.mark.parametrize('address', ['123', '0x' + '2' * 64, '0x' + 'z' * 40])
def test_wrong_address_stops_offline(
    api: Wire, address: str, capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit) as exc:
        run(CASH + 'account get-balance --address ' + address, '')
    assert exc.value.code == 2
    assert address not in capsys.readouterr().out
    assert not api.calls
