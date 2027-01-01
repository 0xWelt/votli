"""Bybit V5 rates are estimates. The endpoint's order ID is simulated."""

import asyncio
import json
import sys
from typing import TYPE_CHECKING

import pytest

from votli import create_exchange

from tests.fixtures import bybit as by
from tests.fixtures import delivery, inverse, options, spot
from tests.helpers import run
from tests.rest_helpers import Wire


if TYPE_CHECKING:
    from votli.core.values import Row


PORTFOLIO: Row = {'unifiedMarginStatus': 5, 'marginMode': 'PORTFOLIO_MARGIN'}
CROSS: Row = {'unifiedMarginStatus': 3, 'marginMode': 'REGULAR_MARGIN'}
E4: Row = {
    'preImrE4': '30',
    'postImrE4': '357',
    'preMmrE4': '21',
    'postMmrE4': '294',
    'orderId': 'simulated',
    'orderLinkId': 'p1',
}
PRE = '--precheck --client-id p1'


@pytest.fixture
def api(monkeypatch: pytest.MonkeyPatch) -> Wire:
    wire = Wire(monkeypatch, 'bybit', 'api.bybit.com')
    wire.login()
    return wire


def quotes(api: Wire, spec: Row = by.PRODUCT, *, book: str = 'linear') -> None:
    api.reply(
        *(
            by.reply({'category': book, 'list': [item]})
            for item in (spec, by.TICKER | {'symbol': spec['symbol']})
        )
    )


@pytest.mark.parametrize(
    ('product', 'spec', 'book'),
    [
        ('usdt_perpetual', by.PRODUCT, 'linear'),
        (
            'usdc_perpetual',
            by.PRODUCT | {'symbol': 'BTCPERP', 'quoteCoin': 'USDC', 'settleCoin': 'USDC'},
            'linear',
        ),
        ('usdt_futures', delivery.DATA[delivery.BYBIT_USDT], 'linear'),
        ('coin_perpetual', inverse.BY, 'inverse'),
        ('coin_futures', delivery.DATA[delivery.BYBIT_COIN], 'inverse'),
    ],
)
def test_portfolio(
    api: Wire, capsys: pytest.CaptureFixture[str], product: str, spec: Row, book: str
) -> None:
    unit = 'base' if book == 'linear' else 'contract'
    cmd = f'--venue bybit --product {product} trade place-order --symbol {spec["symbol"]} --position-mode one-way --position-side short --margin-mode portfolio --unit {unit} --order-type limit --side sell --price 100000 --quantity 10 --post-only'
    assert run(cmd, '--submit') == 3
    assert not api.calls
    capsys.readouterr()
    quotes(api, spec, book=book)
    position = by.POSITION | {'positionIdx': 0, 'symbol': spec['symbol']}
    api.reply(by.reply(PORTFOLIO), by.reply({'category': book, 'list': [position]}), by.reply(E4))
    assert run(cmd, PRE) == 0
    data = json.loads(capsys.readouterr().out)
    assert data['precheckKind'] == 'margin_rates'
    assert data['rateUnit'] == 'fraction'
    assert data['estimate'] == {
        'preImr': '0.0030',
        'preMmr': '0.0021',
        'postImr': '0.0357',
        'postMmr': '0.0294',
    }
    assert data['submitted'] is False
    assert 'simulated' not in str(data)
    assert data['quantityUnit'] == unit
    assert data['marginMode'] == 'portfolio'
    assert [m for m, *_ in api.calls] == ['GET'] * 4 + ['POST']
    assert api.calls[-1][1] == 'https://api.bybit.com/v5/order/pre-check'
    assert api.calls[-1][2]['X-BAPI-SIGN']
    assert (
        data['order']
        == api.body()
        == {
            'category': book,
            'symbol': spec['symbol'],
            'positionIdx': 0,
            'orderLinkId': 'p1',
            'orderType': 'Limit',
            'side': 'Sell',
            'qty': '10',
            'price': '100000',
            'reduceOnly': False,
            'timeInForce': 'PostOnly',
        }
    )


def test_disabled(api: Wire) -> None:
    assert run(by.OPEN.replace('cross', 'isolated'), PRE) == 3
    assert (
        run(
            '--venue bybit --product coin_perpetual trade place-order --symbol BTCUSD --position-side long --margin-mode cross --unit contract --quantity 1 --order-type market --side buy',
            PRE,
        )
        == 3
    )
    assert run(spot.place('bybit'), PRE) == 3
    assert not api.calls


@pytest.mark.parametrize(
    'config',
    [PORTFOLIO, CROSS | {'unifiedMarginStatus': 1}, CROSS | {'marginMode': 'ISOLATED_MARGIN'}],
)
def test_mismatch(api: Wire, config: Row) -> None:
    quotes(api)
    api.reply(by.reply(config))
    assert run(by.OPEN, PRE) == 3
    assert len(api.calls) == 3
    assert api.calls[-1][1].endswith('/account/info')


@pytest.mark.parametrize(
    'reply',
    [
        {
            'retCode': 110007,
            'result': {},
            'retExtInfo': {'post_imr_e4': '500', 'future_order_id': 'private'},
        },
        by.reply(E4 | {'orderLinkId': 'private'}),
        by.reply(E4 | {'postMmrE4': '3.5'}),
        by.reply(E4 | {'preImrE4': None}),
        by.reply(E4 | {'preImrE4': '1e4'}),
        TimeoutError(),
    ],
)
def test_no_fallback(api: Wire, reply: object, capsys: pytest.CaptureFixture[str]) -> None:
    quotes(api)
    api.reply(by.reply(CROSS), by.page(by.POSITION), reply)
    assert run(by.OPEN, PRE) == 1
    data = capsys.readouterr().out
    assert 'private' not in data
    assert 'prechecked' not in data
    assert len(api.calls) == 5
    assert api.calls[-1][1].endswith('/pre-check')


def test_protection(api: Wire, monkeypatch: pytest.MonkeyPatch) -> None:
    for stream in (sys.stdout, sys.stderr):
        monkeypatch.setattr(stream, 'isatty', lambda: True)
    quotes(api)
    api.reply(by.reply(CROSS), by.page(by.POSITION), by.reply(E4))

    async def invoke() -> None:
        async with create_exchange('bybit') as ex:
            result = await ex.trade.place_order(
                symbol=by.SYMBOL,
                side='sell',
                position_side='short',
                margin_mode='cross',
                unit='base',
                order_type='market',
                quantity='0.002',
                precheck=True,
                client_id='p1',
                tp='90000',
                sl='110000',
            )
            assert result.final['protectionVerified'] is False

    asyncio.run(invoke())
    assert api.body()['positionIdx'] == 2
    assert api.body()['takeProfit'] == '90000'
    assert api.body()['stopLoss'] == '110000'


@pytest.mark.parametrize('account', [CROSS, PORTFOLIO])
def test_option_market_protection(
    api: Wire, capsys: pytest.CaptureFixture[str], account: Row
) -> None:
    cmd = (
        options.order('bybit').replace('limit --price 5000', 'market')
        + ' --protect-full-position --tp 6000 --sl 4000'
    )
    mark = options.by({'symbol': options.BY, 'markPrice': '5000', 'lastPrice': '6200'})
    options.spec(api)
    api.reply(mark, by.reply(account), options.by(), mark, by.reply(E4))
    assert run(cmd, PRE) == 0
    response = json.loads(capsys.readouterr().out)
    assert response['protectionScope'] == 'position'
    assert response['protectionVerified'] is False
    assert response['triggerBasis'] == 'mark'
    assert response['premiumCurrency'] == 'USDT'
    assert response['marginMode'] == ('portfolio' if account == PORTFOLIO else 'cross')
    assert response['estimate']['preImr'] == '0.0030'
    assert response['submitted'] is False
    assert api.calls[-1][1].endswith('/order/pre-check')
    assert api.body() == {
        'category': 'option',
        'symbol': options.BY,
        'side': 'Buy',
        'orderType': 'Market',
        'qty': '0.01',
        'orderLinkId': 'p1',
        'reduceOnly': False,
        'takeProfit': '6000',
        'stopLoss': '4000',
    }


def test_option_stops_before_estimate(api: Wire) -> None:
    cmd = options.order('bybit')
    options.spec(api)
    api.reply(by.reply(CROSS | {'marginMode': 'ISOLATED_MARGIN'}))
    assert run(cmd, PRE) == 3
    options.spec(api)
    api.reply(by.reply(CROSS), options.by())
    assert run(cmd.replace('side buy', 'side sell'), PRE) == 1
    options.spec(api)
    api.reply(
        options.by({'symbol': options.BY, 'markPrice': '5000'}),
        by.reply(CROSS),
        options.by(options.position('bybit') | {'takeProfit': '5800', 'stopLoss': '0'}),
    )
    assert (
        run(cmd.replace('limit --price 5000', 'market') + ' --protect-full-position --tp 6000', PRE)
        == 1
    )
    assert all(method == 'GET' for method, *_ in api.calls)
    assert not api.queue


def test_option_rate_identity(api: Wire) -> None:
    options.spec(api)
    api.reply(by.reply(CROSS), options.by(), by.reply(E4 | {'category': 'linear'}))
    assert run(options.order('bybit'), PRE) == 1
    assert len(api.calls) == 4
