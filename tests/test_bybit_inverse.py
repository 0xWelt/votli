"""Inverse Bybit contracts use contract counts on V5 inverse routes."""

import json

import pytest

from tests.fixtures import bybit as by
from tests.fixtures import inverse as inv
from tests.fixtures.usdc import bybit_cases
from tests.helpers import run
from tests.rest_helpers import Wire


PREFIX = inv.P + '--venue bybit '


@pytest.fixture
def api(monkeypatch: pytest.MonkeyPatch) -> Wire:
    wire = Wire(monkeypatch, 'bybit', inv.HOSTS['bybit'])
    wire.login()
    return wire


def inverse(data: list[object]) -> list[object]:
    return json.loads(
        json.dumps(data)
        .replace(json.dumps(by.PRODUCT), json.dumps(inv.BY))
        .replace('"BTCUSDT"', '"BTCUSD"')
        .replace('"linear"', '"inverse"')
        .replace('"0.005"', '"50"')
    )


@pytest.mark.parametrize('key', list(bybit_cases()))
def test_inverse_management(api: Wire, capsys: pytest.CaptureFixture[str], key: str) -> None:
    command, steps = bybit_cases()[key]
    cmd = inv.P + command.replace('BTCUSDT', 'BTCUSD').replace('--unit base', '--unit contract')
    for size in (1, 2, 3):
        cmd = cmd.replace(f'0.00{size}', str(size * 10))
    assert run(cmd, '') == 0
    assert not api.calls
    capsys.readouterr()
    api.reply(*inverse(steps), TimeoutError())
    assert run(cmd) == 6
    result = json.loads(capsys.readouterr().out)
    assert result['product'] == 'coin_perpetual'
    assert result['status'] == 'unknown'
    assert 'vt --venue bybit --product coin_perpetual ' in str(result)
    assert api.body()['category'] == 'inverse'
    assert 'BTCUSDT' not in str(api.calls)
    assert 'linear' not in str(api.calls)
    assert sum(m != 'GET' for m, _, _, _ in api.calls) == 1
    assert not api.queue
    if key == 'batch':
        assert [i['qty'] for i in json.loads(api.calls[-1][-1])['request']] == ['20', '20']


def page(*items: dict[str, object]) -> dict[str, object]:
    return by.reply({'category': 'inverse', 'list': list(items), 'nextPageCursor': ''})


@pytest.mark.parametrize(
    ('cmd', 'detail'),
    [
        ('trade get-fill-history', {'execId': '1', 'feeCurrency': 'USDT'}),
        ('account get-bills', {'id': '3', 'category': 'inverse', 'currency': 'BTC'}),
        ('account get-position-history', {'orderId': '2'}),
        ('trade get-order-history', by.PAST),
        ('trade get-algo-order-history', by.PAST | {'stopOrderType': 'Stop'}),
    ],
)
def test_archive(
    api: Wire,
    cmd: str,
    detail: dict[str, object],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(
        'votli.products.order_history.recent', lambda: (by.BYBIT_END - 604800000, by.BYBIT_END)
    )
    api.reply(page(detail | {'symbol': 'BTCUSD', 'settleCoin': 'BTC'}))
    if 'order-history' in cmd:
        api.reply(page())
    assert run(PREFIX + cmd + ' --symbol BTCUSD', '') == 0
    report = json.loads(capsys.readouterr().out)
    assert report['count'] == 1
    assert report['settle'] == 'BTC'
    assert report['quantityUnit'] == 'contract'
    assert not api.queue
    assert api.params()['category'] == ['inverse']
    if 'bills' in cmd:
        assert api.params()['currency'] == ['BTC']
    else:
        assert api.params()['symbol'] == ['BTCUSD']


def test_no_linear_fallback(api: Wire) -> None:
    api.reply(by.page({'symbol': 'BTCUSD', 'execId': '1'}))
    assert run(PREFIX + 'trade get-fill-history --symbol BTCUSD', '') == 1
    assert len(api.calls) == 1


def test_inverse_lookup_by_reference(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    api.reply(page(by.TRIGGER | {'symbol': 'BTCUSD'}))
    assert run(PREFIX + 'trade get-algo-order --symbol BTCUSD --algo-id abc-123', '') == 0
    assert api.params()['category'] == ['inverse']
    assert api.params()['orderFilter'] == ['StopOrder']
    assert json.loads(capsys.readouterr().out)['data'][0]['symbol'] == 'BTCUSD'
