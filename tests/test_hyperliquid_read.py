"""Use a synthetic, explicit trading address throughout. No wallet or secret input."""

import asyncio
import json
from typing import TYPE_CHECKING

import pytest

from votli import create_exchange

from tests.helpers import run
from tests.rest_helpers import Wire
from tests.test_hyperliquid import CASH, META, PERP, SPOT


if TYPE_CHECKING:
    from unittest.mock import Mock

USER = '0x' + '1' * 40
CLIENT = '0x' + '2' * 32
ARG = ' --address ' + USER
ORDER = {
    'coin': '@107',
    'oid': 9384,
    'cloid': CLIENT,
    'side': 'A',
    'timestamp': 1777777777777,
    'sz': '0.0',
    'origSz': '2.0',
    'limitPx': '10.0',
    'reduceOnly': False,
}
STATE = {
    'status': 'order',
    'order': {'order': ORDER, 'status': 'filled', 'statusTimestamp': 1777777777888},
}
FILL = {
    'coin': 'BTC',
    'side': 'B',
    'tid': 20,
    'oid': 38,
    'time': 1777777777777,
    'fee': '-0.001',
    'feeToken': 'USDC',
    'sz': '1',
    'px': '120',
}
POS = {
    'coin': 'BTC',
    'szi': '-1.50',
    'unrealizedPnl': '0',
    'leverage': {'type': 'cross', 'value': 10},
}
BAL = {'coin': 'USDC', 'token': 0, 'total': '8.80', 'hold': '2.5'}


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
