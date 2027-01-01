import json
import time
from types import SimpleNamespace

import pytest

from votli import PRODUCTS
from votli.core.transport import Response
from votli.products.derivatives import models as dm
from votli.products.derivatives.capabilities import DerivativeCapabilities
from votli.products.derivatives.orders import Orders

from tests import test_bybit as by
from tests import test_triggers as tr
from tests.binance_fixtures import ALGO, product, quote
from tests.helpers import CLIENT_ID, ID, PRODUCT, run
from tests.public import HOSTS, SYMBOLS
from tests.rest_helpers import Wire


VENUES = ('okx', 'binance', 'bybit', 'bitget', 'gate')


def command(venue: str) -> str:
    flags = {
        'okx': '--callback-pct 1.25 --quantity 1',
        'binance': '--callback-pct 1.25 --quantity 0.002 --unit base --trigger-type mark',
        'bitget': '--callback-pct 1.25 --quantity 0.002 --unit base',
        'bybit': '--callback-distance 500 --full-position',
        'gate': '--quantity 1 --callback-pct 1',
    }
    activation = '95' if venue == 'okx' else '95000'
    return f'--venue {venue} trade place-trailing-stop --symbol {SYMBOLS[venue]} --margin-mode cross --position-side short --activation-price {activation} {flags[venue]}'


def quotes(venue: str) -> list[object]:
    if venue == 'binance':
        return [
            {'symbols': [product(orderTypes=['LIMIT', 'MARKET', 'TRAILING_STOP_MARKET'])]},
            quote(markPrice='100000'),
        ]
    if venue == 'okx':
        return [
            {'code': '0', 'data': [PRODUCT]},
            {
                'code': '0',
                'data': [{'instId': ID, 'last': '100', 'ts': str(time.time_ns() // 1_000_000)}],
            },
        ]
    return tr.quotes(venue)


def prepare(venue: str, existing: str = '0') -> list[object]:
    items = tr.prepare(venue, close=True)
    if venue == 'bybit':
        items[-1] = by.page(by.POSITION | {'trailingStop': existing})
    return items


def ack(venue: str) -> object:
    if venue == 'gate':
        return Response(201, b'{"code":0,"data":{"id":"145"}}')
    if venue == 'bybit':
        return by.reply({})
    if venue == 'binance':
        return ALGO | {
            'orderType': 'TRAILING_STOP_MARKET',
            'activatePrice': '95000',
            'callbackRate': '1.25',
            'clientAlgoId': CLIENT_ID,
            'triggerPrice': '0',
        }
    return tr.accepted(venue, close=True)


@pytest.fixture(params=VENUES)
def api(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> Wire:
    v = request.param
    monkeypatch.setattr(
        'votli.products.derivatives.trigger.uuid4', lambda: SimpleNamespace(hex=CLIENT_ID)
    )
    monkeypatch.setattr(Orders, 'new_id', staticmethod(lambda: 'order1'))
    return Wire(monkeypatch, v, HOSTS[v])


def test_preview(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    v = api.venue
    assert run(command(v), '') == 0
    output = json.loads(capsys.readouterr().out)
    assert output['status'] == 'preview'
    assert output['protectionVerified'] is False
    assert not api.calls
    order = output['order']
    if v == 'bybit':
        assert order == {
            'category': 'linear',
            'symbol': 'BTCUSDT',
            'positionIdx': 2,
            'tpslMode': 'Full',
            'trailingStop': '500',
            'activePrice': '95000',
        }
    if v == 'gate':
        assert order['price_offset'] == '1%'
        assert order['reduce_only'] is True
        assert order['amount'] == '1'
        assert order['position_mode'] == 'dual'
    if v == 'okx':
        assert order['ordType'] == 'move_order_stop'
        assert order['callbackRatio'] == '0.0125'
        assert order['side'] == 'buy'
        assert order['posSide'] == 'short'
    if v == 'binance':
        assert order['type'] == 'TRAILING_STOP_MARKET'
        assert order['callbackRate'] == '1.25'
        assert order['activatePrice'] == '95000'
        assert 'triggerPrice' not in order
    if v == 'bitget':
        assert order['planType'] == 'moving_plan'
        assert order['rangeRate'] == '1.25'
        assert order['holdSide'] == 'short'
        assert 'executePrice' not in order


@pytest.mark.parametrize('case', ['accepted', 'timeout', 'invalid'])
def test_wire(api: Wire, case: str, capsys: pytest.CaptureFixture[str]) -> None:
    v = api.venue
    api.login()
    api.reply(
        *quotes(v),
        *prepare(v),
        *quotes(v),
        {
            'accepted': ack(v),
            'timeout': TimeoutError(),
            'invalid': {'retCode': 0, 'result': {'orderId': 'bad'}},
        }[case],
    )
    result = run(command(v))
    out = capsys.readouterr()
    assert result == (0 if case == 'accepted' else 6), out
    assert not api.queue
    assert sum(call[0] == 'POST' for call in api.calls) == 1
    assert (
        '/'
        + {
            'gate': 'autoorder/v1/trail/create',
            'okx': 'order-algo',
            'bitget': 'place-tpsl-order',
            'bybit': 'position/trading-stop',
            'binance': 'algoOrder',
        }[v]
        in api.calls[-1][1]
    )
    data = json.loads(out.out)
    assert data['status'] == ('accepted' if case == 'accepted' else 'unknown')
    if v == 'gate':
        assert data['lookup'].endswith(' --trailing')
        assert ('get-algo-order' if case == 'accepted' else 'get-open-algo-orders') in data[
            'lookup'
        ]
    else:
        assert ('get-positions' if v == 'bybit' else 'get-algo-order') in data['lookup']
    assert 'fake-' not in out.out + out.err


def test_bybit_no_replace(monkeypatch: pytest.MonkeyPatch) -> None:
    api = Wire(monkeypatch, 'bybit', HOSTS['bybit'])
    api.login()
    api.reply(*quotes('bybit'), *prepare('bybit', '42'))
    assert run(command('bybit')) == 1
    assert not api.queue
    assert all(i[0] == 'GET' for i in api.calls)


def test_no_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    api = Wire(monkeypatch, 'gate', HOSTS['gate'])
    assert run(command('gate').replace('trade place-', '--product spot trade place-')) == 3
    assert run(command('binance').replace('--callback-pct', '--callback-distance')) == 3
    assert run(command('bybit').replace('--full-position', '--quantity 0.01 --unit base')) == 3
    assert run(command('bitget').replace('--callback-pct 1.25', '--callback-pct 12')) == 1
    assert not api.calls


def test_net(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    v = api.venue
    assert run(command(v) + ' --position-mode one-way', '') == 0
    order = json.loads(capsys.readouterr().out)['order']
    field, value = {
        'gate': ('position_mode', 'single'),
        'okx': ('reduceOnly', True),
        'binance': ('reduceOnly', 'true'),
        'bitget': ('holdSide', 'sell'),
        'bybit': ('positionIdx', 0),
    }[v]
    assert order[field] == value


def test_changed_binance_rate(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    v = 'binance'
    api = Wire(monkeypatch, v, HOSTS[v])
    api.login()
    monkeypatch.setattr(
        'votli.products.derivatives.trigger.uuid4', lambda: SimpleNamespace(hex=CLIENT_ID)
    )
    result = ack(v)
    assert isinstance(result, dict)
    api.reply(*quotes(v), *prepare(v), *quotes(v), result | {'callbackRate': '2.00'})
    assert run(command(v)) == 6
    assert json.loads(capsys.readouterr().out)['status'] == 'unknown'
    assert sum(call[0] == 'POST' for call in api.calls) == 1


def test_activation_and_unit(monkeypatch: pytest.MonkeyPatch) -> None:
    api = Wire(monkeypatch, 'binance', HOSTS['binance'])
    for cmd in [
        command('bitget').replace('--activation-price 95000', ''),
        command('binance').replace('--unit base', ''),
        command('okx') + ' --callback-distance 50',
        command('bybit').replace('--callback-distance 500', '--callback-distance 0'),
    ]:
        with pytest.raises(SystemExit) as error:
            run(cmd, '')
        assert error.value.code == 2
    assert not api.calls
    api.reply(*quotes('binance'))
    assert run(command('binance').replace('95000', '101000'), '--check') == 1
    assert all(c[0] == 'GET' for c in api.calls)


def test_gate_trail_reconciliation(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    api = Wire(monkeypatch, 'gate', HOSTS['gate'])
    api.login()
    record = {
        'contract': SYMBOLS['gate'],
        'id': '145',
        'settle': 'usdt',
        'price_offset': '0.7%',
        'status': 'open',
        'position_mode': 'dual',
        'user_id': 'PRIVATE',
        'reduce_only': True,
    }
    ack = {'code': 0, 'data': {'order': record}}
    api.reply({'code': 0, 'data': {'orders': [record]}}, ack)
    cmd = '--venue gate trade '
    args = f' --symbol {SYMBOLS["gate"]} --trailing'
    assert run(cmd + 'get-open-algo-orders' + args, '') == 0
    assert '/autoorder/v1/trail/list?' in api.calls[-1][1]
    assert 'PRIVATE' not in capsys.readouterr().out
    args += ' --algo-id 145'
    assert run(cmd + 'get-algo-order' + args, '') == 0
    assert '/autoorder/v1/trail/detail?id=145' in api.calls[-1][1]
    assert json.loads(capsys.readouterr().out)['data'][0]['price_offset'] == '0.7%'
    api.reply(
        *quotes('gate'),
        tr.gt.ACCOUNT,
        ack,
        {'code': 0, 'data': {'order': record | {'status': 'finished', 'status_code': 'cancelled'}}},
    )
    assert run(cmd + 'cancel-algo-order' + args) == 0
    assert api.body() == {'id': 145}
    assert api.calls[-1][1].endswith('/autoorder/v1/trail/stop')
    assert not api.queue
    assert ' --trailing' in capsys.readouterr().out


@pytest.mark.parametrize(
    ('product', 'symbol'), [('coin_perpetual', 'BTCUSD_PERP'), ('coin_futures', 'BTCUSD_991225')]
)
def test_trailing_requires_explicit_contract(
    product: str, symbol: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    api = Wire(monkeypatch, 'binance', HOSTS['binance'])
    cmd = (
        f'--venue binance --product {product} trade place-trailing-stop --symbol {symbol}'
        ' --position-side short --margin-mode cross --quantity 2 --callback-pct 1 --trigger-type mark'
    )
    for mode in ('', '--check', '--submit'):
        with pytest.raises(SystemExit) as error:
            run(cmd, mode)
        assert error.value.code == 2
    capsys.readouterr()
    assert run(cmd + ' --unit contract', '') == 0
    result = json.loads(capsys.readouterr().out)
    assert result['quantityUnit'] == 'contract'
    assert result['order']['quantity'] == '2'
    assert not api.calls


def test_trailing_unit_rules_follow_capabilities() -> None:
    for venues in PRODUCTS.values():
        for adapter in venues.values():
            caps = adapter.capabilities
            if (
                not isinstance(caps, DerivativeCapabilities)
                or not caps.supports(dm.PlaceTrailingStop)
                or caps.trailing_scope != 'quantity'
            ):
                continue
            args = {
                'symbol': 'SYNTH',
                'position_side': 'short',
                'margin_mode': caps.order_margin_modes[0],
                'quantity': '2',
                'trigger_type': caps.trailing_trigger_types[0],
                'callback_' + caps.trailing_callbacks[0]: '1',
                'activation_price': '90',
            }
            if caps.trailing_price_matches:
                args['price_match'] = caps.trailing_price_matches[0]
            request = dm.PlaceTrailingStop.model_validate(args)
            caps.check(request.model_copy(update={'unit': caps.native_unit.value}))
            wrong = 'contract' if caps.native_unit.value == 'base' else 'base'
            with pytest.raises(ValueError, match='单位'):
                caps.check(request.model_copy(update={'unit': wrong}))
            if caps.explicit_unit or caps.native_unit.requires_explicit:
                with pytest.raises(ValueError, match='unit'):
                    caps.check(request)
            else:
                caps.check(request)
