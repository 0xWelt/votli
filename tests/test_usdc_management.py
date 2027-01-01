"""A non-default contract must survive previews, preflight and ambiguous receipts."""

import json
from urllib.parse import urlsplit

import pytest

from tests import test_amend_batch as amend
from tests import test_binance_submit as bn
from tests import test_cancel_all as cancel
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
