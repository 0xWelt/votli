"""Track a gasless order without returning its authority-bearing fields."""

import asyncio
import json
import sys
from typing import TYPE_CHECKING

import pytest

from votli import create_exchange

from tests.fixtures.uniswap import OUTPUT, PREFIX, TOKEN, URL, WALLET, connect
from tests.helpers import run


if TYPE_CHECKING:
    from votli.core import models as m
    from votli.core.values import Row

ORDER_ID = '0x' + 'a5' * 32
TX_ID = '0x' + 'b4' * 32
CMD = PREFIX + 'trade get-order --chain-id 1 --order-id ' + ORDER_ID + ' --swapper ' + WALLET
LEG = {'tokenIn': TOKEN, 'tokenOut': OUTPUT, 'amountIn': '300000000000000000', 'amountOut': '250'}
ORDER: Row = {
    'type': 'DutchLimit',
    'orderId': ORDER_ID,
    'chainId': 1,
    'swapper': WALLET,
    'orderStatus': 'filled',
    'txHash': TX_ID,
    'input': {'token': TOKEN},
    'outputs': [{'token': OUTPUT}],
    'settledAmounts': [LEG],
    'encodedOrder': 'secret-payload',
    'signature': 'secret-sig',
    'cosignature': 'secret-cosig',
}


@pytest.mark.parametrize(
    'state', ['open', 'expired', 'error', 'filled', 'unverified', 'cancelled', 'insufficient-funds']
)
def test_native_status(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], state: str
) -> None:
    api = connect(monkeypatch)
    api.reply({'requestId': 'r', 'orders': [ORDER | {'orderStatus': state}]})
    assert run(CMD + ' --order-type Limit', '') == (6 if state == 'unverified' else 0)
    streams = capsys.readouterr()
    assert 'secret-' not in streams.out + streams.err
    assert 'fake-key' not in streams.out + streams.err
    result = json.loads(streams.out)
    assert result['nativeStatus'] == state
    if state == 'filled':
        assert result['settledAmounts'] == [LEG]
        assert result['txHash'] == TX_ID
    else:
        assert 'settledAmounts' not in result
        assert 'txHash' not in result
    assert len(api.calls) == 1
    method, url, headers, body = api.calls[0]
    assert method == 'GET'
    assert url.split('?')[0] == URL + 'orders'
    assert api.params() == {'orderId': [ORDER_ID], 'orderType': ['Limit']}
    assert headers['x-api-key'] == 'fake-key'
    assert not body


def test_unknown(monkeypatch: pytest.MonkeyPatch) -> None:
    api = connect(monkeypatch)
    api.reply({'requestId': 'r', 'orders': []})

    async def get() -> m.Result:
        async with create_exchange('uniswap', product='swap') as session:
            return await session.trade.get_order(order_id=ORDER_ID, chain_id=1)

    monkeypatch.setattr(sys.stdout, 'isatty', lambda: False)
    with pytest.raises(ValueError, match='交互终端'):
        asyncio.run(get())
    assert not api.calls
    for stream in (sys.stdout, sys.stderr):
        monkeypatch.setattr(stream, 'isatty', lambda: True)
    result = asyncio.run(get())
    assert result.code == 6
    assert result.events[0]['status'] == 'unknown'
    assert len(api.calls) == 1
    assert api.params() == {'orderId': [ORDER_ID]}


@pytest.mark.parametrize(
    'change',
    [
        {'chainId': 10},
        {'type': 'Dutch_V2'},
        {'swapper': OUTPUT},
        {'orderId': TX_ID},
        {'orderStatus': 'done'},
        {'txHash': 'bad'},
        {'settledAmounts': [LEG | {'amountOut': '0'}]},
        {'settledAmounts': [LEG | {'tokenOut': WALLET}]},
        {'settledAmounts': [LEG | {'tokenIn': WALLET}]},
    ],
)
def test_wrong_order(monkeypatch: pytest.MonkeyPatch, change: Row) -> None:
    api = connect(monkeypatch)
    api.reply({'requestId': 'r', 'orders': [ORDER | change]})
    assert run(CMD + ' --order-type Limit', '') == 1
    assert len(api.calls) == 1


def test_multiple_and_bad_id(monkeypatch: pytest.MonkeyPatch) -> None:
    api = connect(monkeypatch)
    with pytest.raises(SystemExit):
        run(CMD.replace(ORDER_ID, 'bad'), '')
    assert not api.calls
    api.reply({'requestId': 'r', 'orders': [ORDER, ORDER]})
    assert run(CMD, '') == 1
    assert len(api.calls) == 1
