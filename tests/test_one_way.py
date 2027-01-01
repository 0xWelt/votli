import json
from typing import TYPE_CHECKING

import pytest

from votli.exchanges.gate.trade import GateOrders
from votli.products.derivatives.orders import Orders

from tests.fixtures import bitget as bg
from tests.fixtures import bybit as by
from tests.fixtures import gate as gt
from tests.fixtures.public import SYMBOLS, public
from tests.helpers import CLIENT_ID, ID, LONG, PERPETUAL_ADAPTERS, PRODUCT, reply, run


if TYPE_CHECKING:
    from unittest.mock import Mock

NET = ' --position-mode one-way'


@pytest.mark.parametrize('venue', list(SYMBOLS))
@pytest.mark.parametrize(
    ('pos', 'side', 'effect'),
    [
        ('long', 'buy', 'open'),
        ('short', 'sell', 'open'),
        ('short', 'buy', 'close'),
        ('long', 'sell', 'close'),
    ],
)
def test_preview(
    venue: str, pos: str, side: str, effect: str, capsys: pytest.CaptureFixture[str], wire: Mock
) -> None:
    unit = PERPETUAL_ADAPTERS[venue].capabilities.native_unit.value
    cmd = f'--venue {venue} trade place-order --symbol {SYMBOLS[venue]} --side {side} --position-side {pos} --order-type market --quantity 1 --unit {unit} --margin-mode cross'
    assert run(cmd + NET, '') == 0
    data = json.loads(capsys.readouterr().out)
    assert (data['positionMode'], data['effect']) == ('one-way', effect)
    wire.credentials.assert_not_called()
    wire.connect.assert_not_called()


@pytest.mark.parametrize(
    ('opening', 'signed', 'expected'),
    [(True, '0', 0), (True, '-1', 1), (False, '1', 0), (False, '-1', 1), (False, '0', 1)],
)
def test_okx_net(wire: Mock, signed: str, expected: int, *, opening: bool) -> None:
    cmd = LONG if opening else LONG.split(' --tp')[0].replace('buy', 'sell')
    wire.http.getresponse.side_effect = [
        reply(PRODUCT),
        reply({'posMode': 'net_mode'}),
        reply({'instId': ID, 'posSide': 'net', 'pos': signed, 'mgnMode': 'isolated'}),
        *([reply()] if not opening else []),
        reply({'ordId': '123', 'sCode': '0', 'clOrdId': CLIENT_ID}),
    ]
    assert run(cmd + NET) == expected
    calls = [c for c in wire.http.request.call_args_list if c.args[0] == 'POST']
    if expected:
        assert not calls
    else:
        assert len(calls) == 1
        item = json.loads(calls[0].kwargs['body'])
        assert item['posSide'] == 'net'
        assert item.get('reduceOnly', False) == (not opening)


@pytest.mark.parametrize('venue', ['bybit', 'bitget', 'gate'])
@pytest.mark.parametrize('operation', ['open', 'close', 'wrong'])
def test_net_orders(monkeypatch: pytest.MonkeyPatch, venue: str, operation: str) -> None:
    api = public(monkeypatch, venue)
    api.login()
    closing = operation == 'close'
    wrong = operation == 'wrong'
    side = 'buy' if closing else 'sell'
    monkeypatch.setattr(Orders, 'new_id', staticmethod(lambda: 'order1'))
    monkeypatch.setattr(GateOrders, 'new_id', staticmethod(lambda: 't-client.1'))
    if venue == 'bybit':
        api.reply(
            by.page(by.TICKER),
            by.reply(by.KEY),
            by.reply({'marginMode': 'REGULAR_MARGIN'}),
            by.page(by.POSITION | {'positionIdx': 0, 'side': 'Buy' if wrong else 'Sell'}),
            by.accepted(),
        )
        cmd = by.OPEN
    elif venue == 'bitget':
        api.reply(
            bg.reply([bg.TICKER]),
            bg.reply(bg.KEY),
            bg.reply(bg.ACCOUNT | {'posMode': 'one_way_mode'}),
            bg.reply(
                [bg.POS | {'posMode': 'one_way_mode', 'holdSide': 'long' if wrong else 'short'}]
            ),
            bg.reply({'orderId': '123', 'clientOid': 'order1'}),
        )
        cmd = bg.OPEN
    else:
        api.reply(
            [gt.TICKER],
            gt.ACCOUNT | {'position_mode': 'single', 'in_dual_mode': False},
            gt.POS | {'mode': 'single', 'size': '2' if wrong else '-2'},
            gt.ORDER | {'is_reduce_only': closing, 'size': '1.5' if closing else '-1.5'},
        )
        cmd = gt.OPEN
    assert run(cmd.replace('sell', side) + NET) == (1 if wrong else 0)
    if wrong:
        assert all(c[0] == 'GET' for c in api.calls)
        return
    item = api.body()
    if venue == 'bybit':
        assert item['positionIdx'] == 0
        assert item['reduceOnly'] is closing
    elif venue == 'bitget':
        assert item['side'] == side
        assert 'tradeSide' not in item
        assert item['reduceOnly'] == ('YES' if closing else 'NO')
    else:
        assert item['size'] == ('1.5' if closing else '-1.5')
        assert item['reduce_only'] is closing


@pytest.mark.parametrize('expected', ['long', 'short'])
def test_bitget_net_plan(monkeypatch: pytest.MonkeyPatch, expected: str) -> None:
    api = public(monkeypatch, 'bitget')
    api.login()
    monkeypatch.setattr(Orders, 'new_id', staticmethod(lambda: 'order1'))
    api.reply(
        bg.reply([bg.TICKER]),
        bg.reply(bg.KEY),
        bg.reply(bg.ACCOUNT | {'posMode': 'one_way_mode'}),
        bg.reply([bg.POS | {'posMode': 'one_way_mode', 'holdSide': expected}]),
        bg.reply({'orderId': '123', 'clientOid': 'order1'}),
    )
    cmd = (
        bg.STOP
        if expected == 'short'
        else bg.STOP.replace('short', 'long').replace('90000', '110000')
    )
    assert run(cmd + NET) == 0
    assert api.body()['holdSide'] == ('buy' if expected == 'long' else 'sell')


def test_single_position_read(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from tests.rest_helpers import Wire

    api = Wire(monkeypatch, 'gate', 'api.gateio.ws')
    api.login()
    api.reply(
        gt.ACCOUNT | {'position_mode': 'single', 'in_dual_mode': False}, gt.POS | {'mode': 'single'}
    )
    assert run('--venue gate account get-positions --symbol ETH_USDT', '') == 0
    assert api.calls[-1][1].endswith('/usdt/positions/ETH_USDT')
    assert json.loads(capsys.readouterr().out)['data'][0]['size'] == '-5.2'
