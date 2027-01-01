"""Quarterly USD-M contracts reuse FAPI and keep the full symbol on every request."""

import json

import pytest

from tests.fixtures import binance_coin as cm
from tests.fixtures import binance_coin_algo as ca
from tests.fixtures import binance_orders as bn
from tests.fixtures import cancel_all as cancel
from tests.fixtures import delivery as d
from tests.fixtures import inverse as inv
from tests.fixtures.binance import ALGO
from tests.fixtures.usdc import binance_requests
from tests.helpers import run
from tests.rest_helpers import Wire


P = '--product usdt_futures '
SYM = d.BINANCE_USDT


def delivery(steps: list[object]) -> list[object]:
    def dated(item: dict[str, object]) -> dict[str, object]:
        if item.get('symbol') != 'BTCUSDT':
            return item
        if 'contractType' in item:
            return item | {k: d.DATA[SYM][k] for k in ('symbol', 'contractType', 'deliveryDate')}
        return item | {'symbol': SYM}

    return json.loads(json.dumps(steps), object_hook=dated)


@pytest.fixture
def api(monkeypatch: pytest.MonkeyPatch) -> Wire:
    api = Wire(monkeypatch, 'binance', 'fapi.binance.com')
    api.login()
    return api


@pytest.mark.parametrize(
    'action',
    ['amend-batch', 'amend', 'batch', 'cancel', 'remove', 'protect', 'trigger', 'trailing'],
)
def test_native_delivery(api: Wire, action: str, capsys: pytest.CaptureFixture[str]) -> None:
    cmd, steps = binance_requests(action)
    command = P + cmd.replace('BTCUSDT', SYM)
    assert run(command, '') == 0
    assert not api.calls
    capsys.readouterr()
    api.reply(*delivery(steps), TimeoutError())
    assert run(command) == 6
    report = json.loads(capsys.readouterr().out)
    assert report['product'] == d.LINEAR
    assert report['status'] == 'unknown'
    assert 'vt --venue binance --product usdt_futures trade get-' in str(report)
    if action == 'remove':
        # FAPI addresses the strategy by ID. Check the series before cancellation.
        assert api.params()['algoId'] == ['456']
        assert SYM in str(report)
        assert any(api.params(i).get('symbol') == [SYM] for i in range(len(api.calls) - 1))
    else:
        assert SYM in str(api.calls[-1])
    assert sum(m != 'GET' for m, *_ in api.calls) == 1
    assert not api.queue


@pytest.mark.parametrize('kind', ['ordinary', 'algo'])
def test_cancel(api: Wire, kind: str) -> None:
    api.reply(
        *delivery([bn.INFO, cancel.snapshot('binance', kind), cancel.accepted('binance', kind), []])
    )
    assert run(P + cancel.command('binance', kind).replace('BTCUSDT', SYM)) == 0
    assert api.params(2)['symbol'] == [SYM]
    assert api.calls[2][0] == 'DELETE'
    assert not api.queue


def test_one_series(api: Wire) -> None:
    cmd = P + '--venue binance trade get-algo-order --symbol ' + SYM + ' --algo-id 456'
    api.reply(*delivery([ALGO]), ALGO)
    assert run(cmd, '') == 0
    assert run(cmd, '') == 1


@pytest.mark.parametrize('field', ['deliveryDate', 'contractType', 'marginAsset'])
def test_futures_only(api: Wire, field: str) -> None:
    cmd, _ = binance_requests('amend')
    api.reply({'symbols': [d.DATA[SYM] | {field: bn.INFO['symbols'][0][field]}]})
    assert run(P + cmd.replace('BTCUSDT', SYM)) in (1, 3)
    assert len(api.calls) == 1


def test_missing_native_stop(api: Wire) -> None:
    cmd, _ = binance_requests('trailing')
    api.reply({'symbols': [d.DATA[SYM] | {'orderTypes': ['MARKET', 'LIMIT']}]})
    assert run(P + cmd.replace('BTCUSDT', SYM)) == 3
    assert len(api.calls) == 1
    assert api.calls[0][0] == 'GET'


def test_foreign_algo_no_cancel(api: Wire) -> None:
    cmd, steps = binance_requests('remove')
    before = delivery(steps)
    before[2] = ALGO
    api.reply(*before)
    assert run(P + cmd.replace('BTCUSDT', SYM)) == 1
    assert all(m == 'GET' for m, *_ in api.calls)


BOTH = [cm.ORDER, cm.SECOND]
ORDER_CHECKS = [*cm.START, *BOTH, *BOTH, *cm.FRESH]


def coin_series(steps: list[object]) -> list[object]:
    def native(item: dict[str, object]) -> dict[str, object]:
        if item.get('symbol') != 'BTCUSD_PERP':
            return item
        if 'contractType' in item:
            return item | {
                k: d.DATA[d.BINANCE_COIN][k] for k in ('symbol', 'contractType', 'deliveryDate')
            }
        return item | {'symbol': d.BINANCE_COIN}

    return json.loads(json.dumps(steps), object_hook=native)


@pytest.fixture
def dapi(monkeypatch: pytest.MonkeyPatch) -> Wire:
    api = d.intercepted(monkeypatch, d.BINANCE_COIN)
    api.login()
    return api


@pytest.mark.parametrize(
    ('raw', 'steps', 'route'),
    [
        (cm.BATCH, [*cm.START, [inv.BPOS], *cm.FRESH], 'batchOrders'),
        (cm.CHANGE, ORDER_CHECKS, 'batchOrders'),
        (cm.AMEND, [*cm.START, cm.ORDER, cm.ORDER, *cm.FRESH], 'order'),
        (cm.DELETE, [*cm.START, BOTH, BOTH], 'batchOrders'),
        (
            ca.REMOVE,
            [*ca.PRICES, *inv.CONFIG, ca.CURRENT, [ca.CURRENT], ca.CURRENT, [ca.CURRENT]],
            'algoOrder',
        ),
        (ca.LIMIT, [*ca.PRICES, *inv.CONFIG, *ca.RESERVED, *ca.PRICES], 'algoOrder'),
        (ca.STOP, [*ca.PRICES, *inv.CONFIG, *ca.RESERVED, *ca.PRICES], 'algoOrder'),
        (ca.OPEN, [*ca.PRICES, *inv.CONFIG, [inv.BPOS], *ca.PRICES], 'algoOrder'),
        (ca.TRAIL, [*ca.PRICES, *inv.CONFIG, *ca.RESERVED, *ca.PRICES], 'algoOrder'),
        (
            cm.P + 'cancel-all-orders' + cm.S + ' --order-kind ordinary',
            [cm.INFO, [cm.ORDER]],
            'allOpenOrders',
        ),
    ],
)
def test_inverse_management(
    dapi: Wire, raw: str, steps: list[object], route: str, capsys: pytest.CaptureFixture[str]
) -> None:
    cmd = raw.replace('coin_perpetual', 'coin_futures').replace('BTCUSD_PERP', d.BINANCE_COIN)
    assert run(cmd, '') == 0
    assert not dapi.calls
    capsys.readouterr()
    dapi.reply(*coin_series(steps), TimeoutError())
    assert run(cmd) == 6
    reply = json.loads(capsys.readouterr().out)
    assert reply['product'] == d.COIN
    assert 'vt --venue binance --product coin_futures trade ' in str(reply)
    assert d.BINANCE_COIN in str(reply)
    assert not dapi.queue
    assert sum(m != 'GET' for m, *_ in dapi.calls) == 1
    assert '/dapi/v1/' + route + '?' in dapi.calls[-1][1]
    assert 'BTCUSD_PERP' not in str(dapi.calls)


def test_inverse_series_isolation(dapi: Wire) -> None:
    lookup = (
        d.prefix(d.BINANCE_COIN)
        + 'trade get-algo-order --symbol '
        + d.BINANCE_COIN
        + ' --algo-id 456'
    )
    dapi.reply(*coin_series([ca.CURRENT]), ca.CURRENT)
    assert run(lookup, '') == 0
    assert run(lookup, '') == 1
    cmd = cm.AMEND.replace('coin_perpetual', 'coin_futures').replace('BTCUSD_PERP', d.BINANCE_COIN)
    dapi.reply(*coin_series([*cm.START]), cm.ORDER)
    assert run(cmd) == 1
    assert all(m == 'GET' for m, *_ in dapi.calls)


def test_inverse_pair_only_one_expiry(dapi: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    row = inv.BPOS | {
        'symbol': d.BINANCE_COIN,
        'positionAmt': '-7',
        'entryPrice': '100',
        'markPrice': '101',
        'unRealizedProfit': '-1',
    }
    dapi.reply([inv.BPOS, row, inv.BPOS | {'symbol': 'BTCUSD_990624'}])
    command = d.prefix(d.BINANCE_COIN) + 'account get-positions --symbol ' + d.BINANCE_COIN
    assert run(command, '') == 0
    report = json.loads(capsys.readouterr().out)
    assert len(report['data']) == 1
    assert report['instId'] == d.BINANCE_COIN
    assert report['data'][0]['pos'] == '7'
    assert report['data'][0]['posSide'] == 'short'
    assert dapi.params()['pair'] == ['BTCUSD']
