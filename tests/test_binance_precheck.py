"""Signed tests use /test exclusively. Never treat synthetic replies as fills."""

import asyncio
import json
import sys
from urllib.parse import urlsplit

import pytest

from votli import create_exchange

from tests.fixtures import binance as bn
from tests.fixtures import delivery, spot
from tests.fixtures.binance_orders import CONFIG, INFO, SHORT
from tests.helpers import run
from tests.rest_helpers import Wire


LIMIT = (
    '--venue binance trade place-order --side sell --symbol '
    + SHORT
    + ' --order-type limit --price 95000'
)
TEST = '--precheck --client-id open.123'


@pytest.fixture
def api(monkeypatch: pytest.MonkeyPatch) -> Wire:
    wire = Wire(monkeypatch, 'binance', 'api.binance.com', 'fapi.binance.com')
    wire.login()
    return wire


def check(api: Wire, report: dict[str, object], path: str) -> None:
    assert report['status'] == 'prechecked'
    assert report['submitted'] is False
    assert report['precheckKind'] == 'test_order'
    assert report['formatTestOnly'] is True
    assert report['matchingEngine'] is False
    assert 'ordId' not in report
    assert 'lookup' not in report
    assert urlsplit(api.calls[-1][1]).path == path
    assert [item[0] for item in api.calls if item[0] != 'GET'] == ['POST']
    assert api.calls[-1][2]['X-MBX-APIKEY'] == 'fake-key'
    params = api.params()
    assert len(params.pop('signature')[0]) == 64
    assert params.pop('timestamp')[0].isdigit()
    assert report['order'] == {k: v[0] for k, v in params.items()}


@pytest.mark.parametrize(
    ('symbol', 'product'),
    [
        (bn.SYMBOL, 'usdt_perpetual'),
        ('BTCUSDC', 'usdc_perpetual'),
        (delivery.BINANCE_USDT, 'usdt_futures'),
    ],
)
def test_usd_m(api: Wire, capsys: pytest.CaptureFixture[str], symbol: str, product: str) -> None:
    terms = delivery.DATA.get(symbol) or bn.product(
        symbol, quoteAsset=symbol[3:], marginAsset=symbol[3:]
    )
    info = {'symbols': [terms]}
    api.reply(
        info, CONFIG, [bn.MARGIN[0] | {'symbol': symbol}], info, bn.ORDER | {'symbol': symbol}
    )
    cmd = f'--product {product} ' + LIMIT.replace(bn.SYMBOL, symbol)
    assert run(cmd, TEST) == 0
    result = json.loads(capsys.readouterr().out)
    check(api, result, '/fapi/v1/order/test')
    assert result['order']['newClientOrderId'] == 'open.123'
    assert result['order']['positionSide'] == 'SHORT'
    assert result['order']['symbol'] == symbol
    assert result['quantityUnit'] == 'base'
    assert 'orderId' not in str(result)


@pytest.mark.parametrize(
    'reply',
    [
        bn.ORDER | {'executedQty': '1'},
        bn.ORDER | {'symbol': 'wrong'},
        bn.ORDER | {'status': 'FILLED'},
        bn.ORDER | {'clientOrderId': 'other'},
        {'code': -1102, 'msg': 'private'},
        [],
        {},
        TimeoutError(),
    ],
)
def test_invalid_simulation(api: Wire, capsys: pytest.CaptureFixture[str], reply: object) -> None:
    api.reply(INFO, CONFIG, bn.MARGIN, INFO, reply)
    assert run(LIMIT, TEST) == 1
    output = capsys.readouterr().out
    assert 'private' not in output
    assert 'prechecked' not in output
    assert len(api.calls) == 5
    assert '/order/test?' in api.calls[-1][1]


def test_format_only_spot(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    assert run(spot.place('binance') + ' --sl 90 --sl-limit 89', TEST) == 3
    assert not api.calls
    capsys.readouterr()
    api.reply(spot.product('binance'), {})
    assert run(spot.place('binance') + ' --post-only', TEST) == 0
    result = json.loads(capsys.readouterr().out)
    check(api, result, '/api/v3/order/test')
    assert result['order']['type'] == 'LIMIT_MAKER'
    assert result['order']['quantity'] == '0.5'


def test_spot_quote(api: Wire, monkeypatch: pytest.MonkeyPatch) -> None:
    for stream in (sys.stderr, sys.stdout):
        monkeypatch.setattr(stream, 'isatty', lambda: True)
    api.reply(spot.product('binance'), {})

    async def invoke() -> None:
        async with create_exchange('binance', product='spot') as ex:
            result = await ex.trade.place_order(
                symbol='BTCUSDT',
                quantity='100',
                unit='quote',
                side='buy',
                order_type='market',
                precheck=True,
            )
            assert result.final['submitted'] is False

    asyncio.run(invoke())
    assert api.params()['quoteOrderQty'] == ['100']
    assert 'quantity' not in api.params()


def test_reject_spot_receipt(api: Wire) -> None:
    api.reply(spot.product('binance'), bn.ORDER)
    assert run(spot.place('binance'), TEST) == 1
    assert len(api.calls) == 2
    assert '/api/v3/order/test?' in api.calls[-1][1]


@pytest.mark.parametrize('product', ['usdt_perpetual', 'usdc_perpetual', 'usdt_futures'])
def test_gtd_precheck(api: Wire, capsys: pytest.CaptureFixture[str], product: str) -> None:
    import time

    symbol = {
        'usdt_perpetual': 'BTCUSDT',
        'usdc_perpetual': 'BTCUSDC',
        'usdt_futures': delivery.BINANCE_USDT,
    }[product]
    end = (int(time.time()) + 900) * 1000
    cmd = (
        f'--product {product} '
        + LIMIT.replace(bn.SYMBOL, symbol)
        + f' --time-in-force gtd --good-till-date {end}'
    )
    terms = delivery.DATA.get(symbol) or bn.product(
        symbol, quoteAsset=symbol[3:], marginAsset=symbol[3:]
    )
    info = {'symbols': [terms | {'timeInForce': ['GTD', 'GTC']}]}
    api.reply(
        info,
        CONFIG,
        [bn.MARGIN[0] | {'symbol': symbol}],
        info,
        bn.ORDER | {'symbol': symbol, 'timeInForce': 'GTD', 'goodTillDate': end},
    )
    assert run(cmd, TEST) == 0
    check(api, json.loads(capsys.readouterr().out), '/fapi/v1/order/test')
    assert api.params()['goodTillDate'] == [str(end)]


@pytest.mark.parametrize('matched', [True, False])
def test_match_test(api: Wire, matched: bool) -> None:
    api.reply(
        INFO,
        bn.depth(),
        CONFIG,
        bn.MARGIN,
        INFO,
        bn.depth(),
        bn.ORDER | {'priceMatch': 'QUEUE' if matched else 'NONE'},
    )
    assert run(LIMIT.replace('--price 95000', '--price-match queue'), TEST) == (0 if matched else 1)
    assert api.params()['priceMatch'] == ['QUEUE']
    assert 'price' not in api.params()


@pytest.mark.parametrize('mode', ['EXPIRE_BOTH', 'EXPIRE_TAKER'])
def test_stp_precheck(api: Wire, mode: str) -> None:
    import time

    end = (int(time.time()) + 1200) * 1000
    info = {'symbols': [bn.product(timeInForce=['GTD'])]}
    reply = bn.ORDER | {'timeInForce': 'GTD', 'goodTillDate': end, 'selfTradePreventionMode': mode}
    api.reply(info, CONFIG, bn.MARGIN, info, reply)
    cmd = LIMIT + f' --time-in-force gtd --good-till-date {end} --self-trade-prevention expire_both'
    assert run(cmd, TEST) == (0 if mode == 'EXPIRE_BOTH' else 1)
    assert api.params()['selfTradePreventionMode'] == ['EXPIRE_BOTH']
