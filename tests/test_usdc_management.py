"""A non-default contract must survive previews, preflight and ambiguous receipts."""

import json
from urllib.parse import urlsplit

import pytest

from tests import test_amend_batch as amend
from tests import test_binance_submit as bn
from tests import test_bitget as bg
from tests import test_bybit as by
from tests import test_cancel_all as cancel
from tests import test_close_position as close
from tests import test_trailing as trail
from tests import test_triggers as trigger
from tests.binance_fixtures import ALGO, MARGIN, ORDER, POSITION, quote
from tests.helpers import run
from tests.rest_helpers import Wire
from tests.test_usdc import HOSTS, P, prefix


def usdc(items: list[object]) -> list[object]:
    return json.loads(json.dumps(items).replace('USDT', 'USDC'))


def binance_requests(action: str) -> tuple[str, list[object]]:
    if action in ('trailing', 'trigger', 'amend-batch'):
        return binance_special(action)
    if action == 'amend':
        return '--venue binance ' + bn.AMEND, [bn.INFO, bn.CONFIG, ORDER, ORDER, bn.INFO]
    if action == 'batch':
        return '--venue binance ' + bn.BATCH, [bn.INFO, bn.CONFIG, MARGIN, bn.INFO]
    if action == 'cancel':
        orders = [ORDER, ORDER | {'orderId': 124, 'clientOrderId': 'open.124'}]
        return '--venue binance ' + bn.CANCEL + ' 124', [
            bn.INFO,
            bn.CONFIG,
            orders,
            orders,
            bn.INFO,
        ]
    if action == 'remove':
        return '--venue binance ' + bn.REMOVE, [
            bn.INFO,
            bn.CONFIG,
            ALGO,
            [ALGO],
            ALGO,
            [ALGO],
            bn.INFO,
        ]
    if action == 'protect':
        price = quote(markPrice='92000')
        return '--venue binance ' + bn.PROTECT, [
            bn.INFO,
            price,
            bn.CONFIG,
            MARGIN,
            [POSITION],
            [ORDER],
            [],
            [POSITION],
            bn.INFO,
            price,
        ]
    raise AssertionError(action)


def binance_special(action: str) -> tuple[str, list[object]]:
    if action == 'amend-batch':
        return amend.cmd('binance'), amend.preflight('binance')
    if action == 'trailing':
        prices = trail.quotes('binance')
        return trail.command('binance'), prices + trail.prepare('binance') + prices
    prices = trigger.quotes('binance')
    return trigger.command('binance'), prices + trigger.prepare('binance', close=False) + prices


@pytest.mark.parametrize(
    ('action', 'method', 'path'),
    [
        ('amend-batch', 'PUT', 'batchOrders'),
        ('amend', 'PUT', 'order'),
        ('batch', 'POST', 'batchOrders'),
        ('cancel', 'DELETE', 'batchOrders'),
        ('remove', 'DELETE', 'algoOrder'),
        ('protect', 'POST', 'algoOrder'),
        ('trigger', 'POST', 'algoOrder'),
        ('trailing', 'POST', 'algoOrder'),
    ],
)
def test_binance_ambiguous_write(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    action: str,
    method: str,
    path: str,
) -> None:
    api = Wire(monkeypatch, 'binance', HOSTS['binance'])
    raw, steps = binance_requests(action)
    command = P + raw.replace('BTCUSDT', 'BTCUSDC')
    assert run(command, '') == 0
    assert not api.calls
    capsys.readouterr()
    api.login()
    api.reply(*usdc(steps), TimeoutError())
    assert run(command) == 6
    result = json.loads(capsys.readouterr().out)
    assert result['product'] == 'usdc_perpetual'
    assert result['status'] == 'unknown'
    assert 'vt --venue binance --product usdc_perpetual trade get-' in str(result)
    writes = [(m, urlsplit(u).path) for m, u, _, _ in api.calls if m != 'GET']
    assert writes == [(method, '/fapi/v1/' + path)]
    assert not api.queue
    assert 'BTCUSDT' not in str(api.calls)
    assert 'BTCUSDT' not in str(result)


@pytest.mark.parametrize('kind', ['ordinary', 'algo'])
def test_binance_cancel_group(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], kind: str
) -> None:
    api = Wire(monkeypatch, 'binance', HOSTS['binance'])
    api.login()
    api.reply(
        *usdc([bn.INFO, cancel.snapshot('binance', kind), cancel.accepted('binance', kind), []])
    )
    assert run(P + cancel.command('binance', kind).replace('BTCUSDT', 'BTCUSDC')) == 0
    result = json.loads(capsys.readouterr().out)
    assert '--product usdc_perpetual trade get-open-' in str(result)
    assert api.params(2)['symbol'] == ['BTCUSDC']
    assert api.calls[2][0] == 'DELETE'
    assert urlsplit(api.calls[2][1]).path == (
        '/fapi/v1/allOpenOrders' if kind == 'ordinary' else '/fapi/v1/algoOpenOrders'
    )


def test_binance_scoped_management(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    api = Wire(monkeypatch, 'binance', HOSTS['binance'])
    api.login()
    api.reply(*usdc([ALGO]))
    assert run(prefix('binance') + 'trade get-algo-order --symbol BTCUSDC --algo-id 456', '') == 0
    assert json.loads(capsys.readouterr().out)['product'] == 'usdc_perpetual'
    assert (
        run(prefix('binance') + bn.BATCH.replace('BTCUSDT', 'BTCUSDC') + ' --order 90000 1' * 4, '')
        == 3
    )
    assert len(api.calls) == 1


def perp(steps: list[object]) -> list[object]:
    # Update values only. Bitget names its minimum notional minTradeUSDT on both books.
    return json.loads(
        json.dumps(steps).replace('"BTCUSDT"', '"BTCPERP"').replace('"USDT"', '"USDC"')
    )


def bybit_cases() -> dict[str, tuple[str, list[object]]]:
    info = by.page(by.PRODUCT)
    prices = [info, by.page(by.TICKER)]
    margin = by.reply({'marginMode': 'REGULAR_MARGIN'})
    key = by.reply(by.KEY)
    current = by.page(by.POSITION)
    opening = [*prices, key, margin, current]
    stop = by.page(by.TRIGGER)
    trade = '--venue bybit trade '
    trigger_prices = trigger.quotes('bybit')
    trailing_prices = trail.quotes('bybit')
    return {
        'amend-batch': (amend.cmd('bybit'), amend.preflight('bybit')),
        'batch': (by.BATCH, opening),
        'batch-stops': (by.BATCH_STOPS, opening + prices),
        'amend': (
            trade + 'amend-order --symbol BTCUSDT --order-id abc-123 --price 101000',
            [*prices, key, by.page(by.EXISTING)],
        ),
        'cancel-many': (
            trade + 'cancel-order --symbol BTCUSDT --order-ids abc-123 def-456',
            [*prices, key, by.page(by.EXISTING), by.page(by.EXISTING | {'orderId': 'def-456'})],
        ),
        'protect': (by.STOP + ' --sl 110000', opening),
        'amend-stop': (
            trade
            + 'amend-algo-order'
            + by.DIRECTION
            + ' --quantity 0.001 --tp 92000 --algo-id abc-123',
            opening + [stop],
        ),
        'cancel-stop': (
            trade + 'cancel-algo-order --symbol BTCUSDT --algo-id abc-123',
            [*prices, key, stop],
        ),
        'trigger': (
            trigger.command('bybit'),
            trigger_prices + trigger.prepare('bybit', close=False) + trigger_prices,
        ),
        'trailing': (
            trail.command('bybit'),
            trailing_prices + trail.prepare('bybit') + trailing_prices,
        ),
        'close': (close.command('bybit'), [info, key, margin, current]),
        'cancel-all': (cancel.command('bybit', 'algo'), [info, stop]),
    }


@pytest.mark.parametrize(
    ('action', 'route'),
    [
        ('amend-batch', 'order/amend-batch'),
        ('batch', 'order/create-batch'),
        ('batch-stops', 'order/create-batch'),
        ('amend', 'order/amend'),
        ('cancel-many', 'order/cancel-batch'),
        ('protect', 'position/trading-stop'),
        ('amend-stop', 'order/amend'),
        ('cancel-stop', 'order/cancel'),
        ('trigger', 'order/create'),
        ('trailing', 'position/trading-stop'),
        ('close', 'order/create'),
        ('cancel-all', 'order/cancel-all'),
    ],
)
def test_bybit_ambiguous_write(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], action: str, route: str
) -> None:
    api = Wire(monkeypatch, 'bybit', HOSTS['bybit'])
    raw, steps = bybit_cases()[action]
    cmd = P + raw.replace('BTCUSDT', 'BTCPERP')
    assert run(cmd, '') == 0
    assert not api.calls
    capsys.readouterr()
    api.login()
    api.reply(
        *perp(steps),
        TimeoutError(),
    )
    assert run(cmd) == 6
    result = json.loads(capsys.readouterr().out)
    assert result['status'] == 'unknown'
    assert result['product'] == 'usdc_perpetual'
    assert 'vt --venue bybit --product usdc_perpetual ' in str(result)
    assert 'vt --venue bybit trade' not in str(result)
    assert 'BTCUSDT' not in str(api.calls)
    assert [urlsplit(u).path for m, u, _, _ in api.calls if m != 'GET'] == ['/v5/' + route]
    assert not api.queue
    assert api.body()['category'] == 'linear'
    assert 'BTCPERP' in str(api.body())


def test_bybit_scoped_stop(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    api = Wire(monkeypatch, 'bybit', HOSTS['bybit'])
    api.login()
    api.reply(by.page(by.TRIGGER | {'symbol': 'BTCPERP'}))
    assert run(prefix('bybit') + 'trade get-algo-order --symbol BTCPERP --algo-id abc-123', '') == 0
    assert json.loads(capsys.readouterr().out)['product'] == 'usdc_perpetual'
    assert api.params()['orderFilter'] == ['StopOrder']
    assert api.params()['symbol'] == ['BTCPERP']


def bitget_cases() -> dict[str, tuple[str, list[object]]]:
    info = bg.reply([bg.PRODUCT])
    prices = [info, bg.reply([bg.TICKER])]
    preflight = [*prices, bg.reply(bg.KEY), bg.reply(bg.ACCOUNT)]
    positions = bg.reply([bg.POS])
    plan = bg.reply({'entrustedList': [bg.PLAN]})
    trade = '--venue bitget trade '
    trigger_prices = trigger.quotes('bitget')
    trailing_prices = trail.quotes('bitget')
    return {
        'batch': (bg.BATCH, preflight),
        'amend': (bg.AMEND, [*preflight, bg.reply(bg.ORDER)]),
        'cancel-many': (
            trade + 'cancel-order --symbol BTCUSDT --order-ids 123 456',
            [*preflight, bg.reply(bg.ORDER), bg.reply(bg.ORDER | {'orderId': '456'})],
        ),
        'protect': (bg.STOP, [*preflight, positions]),
        'amend-stop': (
            bg.STOP.replace('place-algo', 'amend-algo') + ' --algo-id 123',
            [*preflight, positions, plan],
        ),
        'cancel-stop': (
            trade + 'cancel-algo-order --symbol BTCUSDT --algo-id 123',
            [*preflight, plan],
        ),
        'trigger': (
            trigger.command('bitget'),
            trigger_prices + trigger.prepare('bitget', close=False) + trigger_prices,
        ),
        'trailing': (
            trail.command('bitget'),
            trailing_prices + trail.prepare('bitget') + trailing_prices,
        ),
        'close': (
            close.command('bitget'),
            [info, bg.reply(bg.KEY), bg.reply(bg.ACCOUNT), positions],
        ),
        'cancel-all': (
            cancel.command('bitget', 'ordinary'),
            [info, cancel.snapshot('bitget', 'ordinary')],
        ),
        'cancel-trigger': (
            cancel.command('bitget', 'trigger'),
            [info, cancel.snapshot('bitget', 'trigger')],
        ),
    }


@pytest.mark.parametrize(
    ('action', 'route'),
    [
        ('batch', 'batch-place-order'),
        ('amend', 'modify-order'),
        ('cancel-many', 'batch-cancel-orders'),
        ('protect', 'place-tpsl-order'),
        ('amend-stop', 'modify-tpsl-order'),
        ('cancel-stop', 'cancel-plan-order'),
        ('trigger', 'place-plan-order'),
        ('trailing', 'place-tpsl-order'),
        ('close', 'close-positions'),
        ('cancel-all', 'batch-cancel-orders'),
        ('cancel-trigger', 'cancel-plan-order'),
    ],
)
def test_bitget_ambiguous_write(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], action: str, route: str
) -> None:
    api = Wire(monkeypatch, 'bitget', HOSTS['bitget'])
    raw, steps = bitget_cases()[action]
    cmd = P + raw.replace('BTCUSDT', 'BTCPERP')
    assert run(cmd, '') == 0
    assert not api.calls
    capsys.readouterr()
    api.login()
    api.reply(
        *perp(steps),
        TimeoutError(),
    )
    assert run(cmd) == 6
    result = json.loads(capsys.readouterr().out)
    assert result['status'] == 'unknown'
    assert result['product'] == 'usdc_perpetual'
    assert 'vt --venue bitget --product usdc_perpetual ' in str(result)
    assert 'vt --venue bitget trade' not in str(result)
    assert 'USDT' not in str(api.calls)
    assert [urlsplit(u).path for m, u, _, _ in api.calls if m != 'GET'] == [
        '/api/v2/mix/order/' + route
    ]
    assert not api.queue
    assert api.body()['productType'] == 'USDC-FUTURES'
    assert api.body()['symbol'] == 'BTCPERP'
    if action in ('close', 'amend'):
        assert 'marginCoin' not in api.body()
    else:
        assert api.body()['marginCoin'] == 'USDC'
    if action == 'amend':
        assert '--client-id ' + str(api.body()['newClientOid']) in str(result)


@pytest.mark.parametrize(
    'info',
    [
        bg.ACCOUNT,
        bg.ACCOUNT | {'marginCoin': 'USDC', 'productType': 'USDT-FUTURES'},
        bg.ACCOUNT | {'marginCoin': 'USDC', 'symbol': 'ETHPERP'},
    ],
)
def test_bitget_wrong_account(monkeypatch: pytest.MonkeyPatch, info: object) -> None:
    api = Wire(monkeypatch, 'bitget', HOSTS['bitget'])
    api.login()
    cmd, steps = bitget_cases()['close']
    api.reply(
        *perp(steps[:2]),
        bg.reply(info),
    )
    assert run(P + cmd.replace('BTCUSDT', 'BTCPERP')) == 1
    assert all(m == 'GET' for m, _, _, _ in api.calls)
    assert api.params()['marginCoin'] == ['USDC']
