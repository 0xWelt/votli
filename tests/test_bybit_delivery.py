"""Bybit V5 dated contracts keep the full series through order and archive lookups."""

import json

import pytest

from tests.fixtures import bybit as by
from tests.fixtures import delivery as d
from tests.fixtures.usdc import bybit_cases
from tests.helpers import run
from tests.rest_helpers import Wire


SYMBOLS = {d.LINEAR: d.BYBIT_USDT, d.COIN: d.BYBIT_COIN}


@pytest.fixture
def api(monkeypatch: pytest.MonkeyPatch) -> Wire:
    wire = Wire(monkeypatch, 'bybit', 'api.bybit.com')
    wire.login()
    return wire


def case(product: str, key: str) -> tuple[str, list[object]]:
    symbol = SYMBOLS[product]
    command, steps = bybit_cases()[key]
    cmd = '--product ' + product + ' ' + command.replace('BTCUSDT', symbol)
    data = (
        json.dumps(steps)
        .replace(json.dumps(by.PRODUCT), json.dumps(d.DATA[symbol]))
        .replace('"BTCUSDT"', json.dumps(symbol))
    )
    if product == d.COIN:
        data = data.replace('"linear"', '"inverse"').replace('"0.005"', '"50"')
        cmd = cmd.replace('--unit base', '--unit contract')
        for size in (1, 2, 3):
            cmd = cmd.replace(f'0.00{size}', str(size * 10))
    return cmd, json.loads(data)


@pytest.mark.parametrize('product', list(SYMBOLS))
@pytest.mark.parametrize('key', list(bybit_cases()))
def test_management(api: Wire, key: str, product: str, capsys: pytest.CaptureFixture[str]) -> None:
    cmd, steps = case(product, key)
    assert run(cmd, '') == 0
    assert not api.calls
    capsys.readouterr()
    api.reply(*steps, TimeoutError())
    assert run(cmd) == 6
    result = json.loads(capsys.readouterr().out)
    assert result['product'] == product
    assert result['status'] == 'unknown'
    assert f'vt --venue bybit --product {product} ' in str(result)
    assert api.body()['category'] == ('linear' if product == d.LINEAR else 'inverse')
    assert SYMBOLS[product] in str(api.body())
    assert sum(m != 'GET' for m, *_ in api.calls) == 1
    assert not api.queue


@pytest.mark.parametrize('product', list(SYMBOLS))
@pytest.mark.parametrize(
    ('cmd', 'record'),
    [
        ('trade get-fill-history', {'execId': '23'}),
        ('account get-bills', {'id': '27'}),
        ('account get-position-history', {'orderId': '99'}),
        ('trade get-order-history', by.PAST),
        ('trade get-algo-order-history', by.PAST | {'stopOrderType': 'Stop'}),
        ('trade get-algo-order --algo-id abc-123', by.TRIGGER),
    ],
)
def test_read(
    api: Wire,
    product: str,
    cmd: str,
    record: dict[str, object],
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        'votli.products.order_history.recent', lambda: (by.BYBIT_END - 604800000, by.BYBIT_END)
    )
    symbol = SYMBOLS[product]
    category, asset = ('linear', 'USDT') if product == d.LINEAR else ('inverse', 'BTC')
    data = record | {'symbol': symbol, 'settleCoin': asset, 'currency': asset, 'category': category}
    api.reply(by.reply({'category': category, 'list': [data], 'nextPageCursor': ''}))
    if 'order-history' in cmd:
        api.reply(by.reply({'category': category, 'list': [], 'nextPageCursor': ''}))
    assert run(f'--venue bybit --product {product} ' + cmd + ' --symbol ' + symbol, '') == 0
    report = json.loads(capsys.readouterr().out)
    assert report['product'] == product
    assert report['data'][0]['symbol'] == symbol
    assert report['quantityUnit'] == ('contract' if product == d.COIN else 'base')
    if 'algo-id' not in cmd:
        assert report['settle'] == asset
    assert api.params()['category'] == [category]
    if 'bills' in cmd:
        assert api.params()['currency'] == [asset]
    else:
        assert api.params()['symbol'] == [symbol]
    assert not api.queue


@pytest.mark.parametrize('key', ['close', 'cancel-all', 'trigger', 'trailing', 'batch'])
@pytest.mark.parametrize('product', list(SYMBOLS))
def test_expired_while_checking(
    product: str,
    api: Wire,
    key: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    cmd, steps = case(product, key)
    monkeypatch.setattr(
        'votli.products.market.expiry.time.time_ns',
        lambda: (d.DATE - int(bool(api.queue))) * 1000000,
    )
    api.reply(*steps)
    assert run(cmd) == 1
    assert json.loads(capsys.readouterr().out)['status'] == 'not_sent'
    assert not api.queue
    assert all(m == 'GET' for m, *_ in api.calls)


def test_reject_wrong_inverse_margin(api: Wire) -> None:
    api.reply(
        by.reply(
            {
                'category': 'inverse',
                'list': [{'symbol': d.BYBIT_COIN, 'execId': '23', 'settleCoin': 'USDT'}],
                'nextPageCursor': '',
            }
        )
    )
    assert run(d.prefix(d.BYBIT_COIN) + 'trade get-fill-history --symbol ' + d.BYBIT_COIN, '') == 1
    assert len(api.calls) == 1
