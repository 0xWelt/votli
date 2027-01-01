import json
from types import SimpleNamespace

import pytest

from votli.core import transport
from votli.products.derivatives.orders import Orders

from tests.fixtures import bitget as bg
from tests.fixtures import bybit as by
from tests.fixtures import gate as gt
from tests.fixtures.binance import ALGO, product
from tests.fixtures.binance_orders import CONFIG
from tests.fixtures.okx_algos import ACK, CURRENT
from tests.fixtures.public import HOSTS, SYMBOLS
from tests.fixtures.triggers import accepted, command, prepare, quotes
from tests.helpers import CLIENT_ID, PRODUCT, run
from tests.rest_helpers import Wire


@pytest.fixture(params=list(SYMBOLS))
def api(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> Wire:
    name = request.param
    monkeypatch.setattr(
        'votli.products.derivatives.trigger.uuid4', lambda: SimpleNamespace(hex=CLIENT_ID)
    )
    monkeypatch.setattr(Orders, 'new_id', staticmethod(lambda: 'order1'))
    return Wire(monkeypatch, name, HOSTS[name])


def test_limit_preview(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    cmd = command(api.venue, limit=True)
    for direction in ('up', 'down'):
        assert run(cmd.replace('up', direction), '') == 0
        data = json.loads(capsys.readouterr().out)
        assert data['effect'] == 'open'
        assert data['triggerDirection'] == direction
        body = data['order']
        if api.venue == 'binance':
            assert body['type'] == ('STOP' if direction == 'down' else 'TAKE_PROFIT')
            assert body['price'] == '105000'
        elif api.venue == 'okx':
            assert body['orderPx'] == '110'
        elif api.venue == 'gate':
            assert body['initial']['tif'] == 'gtc'
            assert body['trigger']['rule'] == (1 if direction == 'up' else 2)
        else:
            assert body['price'] == '105000'
    assert not api.calls


def check_payload(api: Wire, *, close: bool) -> None:
    assert sum(call[0] != 'GET' for call in api.calls) == 1
    assert api.calls[-1][0] == 'POST'
    venue = api.venue
    url = api.calls[-1][1].split('?')[0]
    if venue == 'binance':
        assert url.endswith('/algoOrder')
        assert api.params()['type'] == ['STOP_MARKET' if close else 'TAKE_PROFIT_MARKET']
        assert api.params()['positionSide'] == ['SHORT']
        assert 'reduceOnly' not in api.params()
        return
    body = api.body()
    if venue == 'okx':
        assert url.endswith('/order-algo')
        assert body['ordType'] == 'trigger'
        assert body['triggerPxType'] == 'mark'
        assert body['orderPx'] == '-1'
        assert body['posSide'] == 'short'
        assert body['side'] == ('buy' if close else 'sell')
    elif venue == 'gate':
        assert url.endswith('/price_orders')
        assert isinstance(body['initial'], dict)
        assert body['initial']['reduce_only'] == close
        assert body['initial']['amount'] == ('1' if close else '-1')
        assert body['trigger'] == {'price_type': 1, 'rule': 1, 'strategy_type': 0, 'price': '2100'}
    elif venue == 'bitget':
        assert url.endswith('/place-plan-order')
        assert body['triggerType'] == 'mark_price'
        assert body['side'] == 'sell'
        assert body['tradeSide'] == ('close' if close else 'open')
        assert body['planType'] == 'normal_plan'
    else:
        assert url.endswith('/order/create')
        assert body['triggerDirection'] == 1
        assert body['triggerBy'] == 'MarkPrice'
        assert body['positionIdx'] == 2
        assert body['reduceOnly'] == close


@pytest.mark.parametrize('case', ['open', 'close', 'timeout', 'crossed'])
def test_submit(api: Wire, case: str, capsys: pytest.CaptureFixture[str]) -> None:
    v = api.venue
    close = case == 'close'
    api.login()
    api.reply(*quotes(v), *prepare(v, close=close), *quotes(v, moved=case == 'crossed'))
    if case != 'crossed':
        api.reply(TimeoutError() if case == 'timeout' else accepted(v, close=close))
    code = run(command(v, close=close))
    out = capsys.readouterr()
    assert 'fake-' not in out.out + out.err
    assert code == {'crossed': 1, 'timeout': 6}.get(case, 0), out
    assert not api.queue
    if case == 'crossed':
        assert all(c[0] == 'GET' for c in api.calls)
    else:
        check_payload(api, close=close)
        result = json.loads(out.out)
        assert result['status'] == ('unknown' if case == 'timeout' else 'accepted')
        assert 'algo-order' in result['lookup']
        assert result['lookup'].endswith(' --trigger') == (v == 'bitget')


def test_bad_trigger(api: Wire) -> None:
    cmd = command(api.venue)
    for flags in (' --price 120', ' --reduce-only', ' --tp 120', ' --trigger-type last'):
        with pytest.raises(SystemExit):
            run(cmd + flags)
    assert not api.calls


def test_cancel_open_trigger(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    v = api.venue
    api.login()
    oid = {'okx': '456', 'bybit': 'abc-123', 'binance': '456'}.get(v, '123')
    if v == 'okx':
        item = {
            'code': '0',
            'data': [
                CURRENT
                | {'ordType': 'trigger', 'side': 'sell', 'triggerPx': '110', 'reduceOnly': 'false'}
            ],
        }
        api.reply(
            {'code': '0', 'data': [PRODUCT]},
            *prepare(v, close=False),
            item,
            item,
            {'code': '0', 'data': [ACK]},
        )
    elif v == 'binance':
        info = {'symbols': [product()]}
        leg = ALGO | {'side': 'SELL'}
        api.reply(
            info,
            CONFIG,
            leg,
            [leg],
            leg,
            [leg],
            info,
            {'algoId': 456, 'clientAlgoId': 'c-456', 'code': '200', 'msg': 'success'},
        )
    elif v == 'bybit':
        api.reply(
            *quotes(v),
            by.reply(by.KEY),
            by.page(by.TRIGGER | {'side': 'Sell', 'reduceOnly': False}),
            by.reply({'orderId': oid}),
        )
    elif v == 'bitget':
        api.reply(
            *quotes(v),
            *prepare(v, close=False),
            bg.reply({'entrustedList': [bg.PLAN | {'planType': 'normal_plan'}]}),
            bg.reply({'successList': [{'orderId': '123'}], 'failureList': []}),
        )
    else:
        item_gt = gt.PLAN | {'order_type': ''}
        api.reply(
            *quotes(v),
            gt.ACCOUNT,
            item_gt,
            item_gt | {'status': 'finished', 'finish_as': 'cancelled'},
        )
    assert (
        run(f'--venue {v} trade cancel-algo-order --symbol {SYMBOLS[v]} --algo-id {oid} --trigger')
        == 0
    )
    assert sum(c[0] != 'GET' for c in api.calls) == 1
    if v == 'bitget':
        assert api.body()['planType'] == 'normal_plan'
        assert json.loads(capsys.readouterr().out)['results'][0]['lookup'].endswith(' --trigger')


@pytest.mark.parametrize('action', ['get-algo-order --algo-id 123', 'get-open-algo-orders'])
def test_bitget_read(action: str, monkeypatch: pytest.MonkeyPatch) -> None:
    api = Wire(monkeypatch, 'bitget', HOSTS['bitget'])
    api.login()
    cmd = f'--venue bitget trade {action} --symbol BTCUSDT --trigger'
    for plan, exit_code in [('normal_plan', 0), ('loss_plan', 1)]:
        api.reply(bg.reply({'entrustedList': [bg.PLAN | {'planType': plan}]}))
        assert run(cmd, '') == exit_code
        assert api.params()['planType'] == ['normal_plan']
    assert all(c[0] == 'GET' for c in api.calls)


@pytest.mark.parametrize('close', [False, True])
def test_one_way_preview(api: Wire, capsys: pytest.CaptureFixture[str], *, close: bool) -> None:
    v = api.venue
    assert run(command(v, close=close) + ' --position-mode one-way', '') == 0
    data = json.loads(capsys.readouterr().out)
    order = data['order']
    assert data['effect'] == ('close' if close else 'open')
    if v == 'okx':
        assert order['posSide'] == 'net'
        assert order.get('reduceOnly', False) is close
    elif v == 'binance':
        assert order['positionSide'] == 'BOTH'
        assert order.get('reduceOnly') == ('true' if close else None)
    elif v == 'gate':
        assert order['initial']['reduce_only'] is close
    elif v == 'bitget':
        assert 'tradeSide' not in order
        assert order['side'] == ('buy' if close else 'sell')
        assert order['reduceOnly'] == ('yes' if close else 'no')
    else:
        assert order['positionIdx'] == 0
        assert order['reduceOnly'] is close
    assert not api.calls


def test_mismatched_ack(api: Wire) -> None:
    v = api.venue
    api.login()
    replies = {
        'okx': {'code': '0', 'data': [ACK | {'algoClOrdId': 'other'}]},
        'binance': ALGO | {'clientAlgoId': CLIENT_ID, 'triggerPrice': '105000'},
        'bybit': by.reply({'orderId': '901', 'orderLinkId': 'other'}),
        'bitget': bg.reply({'orderId': '123', 'clientOid': 'other'}),
        'gate': transport.Response(201, b'{"id":134,"id_string":"143"}'),
    }
    api.reply(*quotes(v), *prepare(v, close=False), *quotes(v), replies[v])
    assert run(command(v)) == 6
    assert sum(c[0] != 'GET' for c in api.calls) == 1
