"""OKX estimates are private and never enter a submission path."""

import asyncio
import json
import sys
from typing import TYPE_CHECKING

import pytest

from votli import OKX
from votli.core.errors import InvalidRequestError

from tests.fixtures import delivery, inverse, options, spot
from tests.fixtures.okx import page
from tests.helpers import ID, LONG, PRODUCT, run
from tests.rest_helpers import Wire


if TYPE_CHECKING:
    from votli.core.values import Row


CONFIG = {'acctLv': '3', 'posMode': 'long_short_mode'}
METRICS = {'imr': '5', 'imrChg': '2', 'mmr': '1', 'mmrChg': '-0.25'}
DISTANCE = '-57693.044376796888536773622035980224609375'


@pytest.fixture
def api(monkeypatch: pytest.MonkeyPatch) -> Wire:
    client = Wire(monkeypatch, 'okx', 'openapi.okx.com')
    client.login()
    return client


@pytest.mark.parametrize(
    ('product', 'terms'),
    [
        ('usdt_perpetual', PRODUCT),
        ('coin_perpetual', inverse.OK),
        ('coin_futures', delivery.DATA[delivery.OKX]),
    ],
)
def test_fixed_precheck(
    api: Wire, capsys: pytest.CaptureFixture[str], product: str, terms: Row
) -> None:
    api.reply(
        page(terms),
        page(CONFIG),
        page(METRICS | {'liqPxDiff': DISTANCE, 'posBal': '', 'junk': 'private'}),
    )
    cmd = f'--venue okx --product {product} trade place-order --symbol {terms["instId"]} --quantity 1 --unit contract --order-type limit --time-in-force ioc --price 100 --margin-mode cross --side buy --position-side long --tp 110 --sl 90 --tp-type mark --sl-limit 89'
    assert run(cmd, '--precheck') == 0
    result = json.loads(capsys.readouterr().out)
    assert result['status'] == 'prechecked'
    assert result['submitted'] is False
    assert result['precheckKind'] == 'margin_change'
    assert result['quantityUnit'] == 'contract'
    assert result['estimate']['mmrChg'] == '-0.25'
    assert result['estimate']['liqPxDiff'] == DISTANCE
    assert result['estimate']['posBal'] is None
    assert 'private' not in str(result)
    assert result['notEvaluated'] == ['stpMode']
    assert result['protectionVerified'] is False
    assert [m for m, *_ in api.calls] == ['GET', 'GET', 'POST']
    assert api.calls[-1][1] == 'https://openapi.okx.com/api/v5/trade/order-precheck'
    assert api.calls[-1][2]['OK-ACCESS-SIGN']
    assert (
        result['order']
        == api.body()
        == {
            'instId': terms['instId'],
            'ordType': 'ioc',
            'side': 'buy',
            'posSide': 'long',
            'tdMode': 'cross',
            'sz': '1',
            'px': '100',
            'attachAlgoOrds': [
                {
                    'tpTriggerPx': '110',
                    'tpTriggerPxType': 'mark',
                    'tpOrdPx': '-1',
                    'slTriggerPx': '90',
                    'slTriggerPxType': 'last',
                    'slOrdPx': '89',
                }
            ],
        }
    )


def test_modes_and_public_check(
    api: Wire, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    assert run(LONG, '') == 0
    assert not api.calls
    api.reply(page(PRODUCT))
    assert run(LONG, '--check') == 0
    assert len(api.calls) == 1
    assert 'OK-ACCESS-KEY' not in api.calls[0][2]
    for flag in ('--submit', '--check'):
        with pytest.raises(SystemExit) as error:
            run(LONG, '--precheck ' + flag)
        assert error.value.code == 2
    assert run(LONG, '--precheck --client-id a1') == 3
    assert (
        run(
            LONG.split('--order-type')[0] + '--order-type market --tp-pct 5 --trigger-type last',
            '--precheck',
        )
        == 3
    )
    assert (
        run(
            '--venue gate trade place-order --symbol BTC_USDT --position-side long --side buy --order-type limit --quantity 1 --unit contract --price 100 --margin-mode cross',
            '--precheck',
        )
        == 3
    )
    monkeypatch.setattr(sys.stdin, 'isatty', lambda: False)
    capsys.readouterr()
    api.reply(page(PRODUCT), page(CONFIG), page(METRICS))
    assert run(LONG, '--precheck') == 0
    estimate = json.loads(capsys.readouterr().out)
    assert estimate['status'] == 'prechecked'
    assert estimate['submitted'] is False
    assert [method for method, *_ in api.calls] == ['GET', 'GET', 'GET', 'POST']
    assert api.calls[-1][1].endswith('/order-precheck')
    assert api.calls[-1][2]['OK-ACCESS-SIGN']


@pytest.mark.parametrize('level', ['1', '2', '4', None])
def test_account_gate(api: Wire, level: str | None) -> None:
    api.reply(page(PRODUCT), page(CONFIG | {'acctLv': level}))
    assert run(LONG, '--precheck') == 3
    assert len(api.calls) == 2


@pytest.mark.parametrize(
    'reply',
    [
        page(),
        page(METRICS, METRICS),
        page(METRICS | {'imr': ''}),
        page(METRICS | {'mmrChg': 'nan'}),
        page(METRICS | {'ordId': '123'}),
        page(METRICS | {'instId': 'another'}),
        {'code': '51008', 'msg': 'private', 'data': [METRICS]},
        TimeoutError(),
    ],
)
def test_bad_estimate_is_never_replayed(
    api: Wire, capsys: pytest.CaptureFixture[str], reply: object
) -> None:
    api.reply(page(PRODUCT), page(CONFIG), reply)
    assert run(LONG, '--precheck') == 1
    out = capsys.readouterr().out
    assert 'private' not in out
    assert 'prechecked' not in out
    assert len(api.calls) == 3
    assert api.calls[-1][1].endswith('/order-precheck')


def test_portfolio_python(api: Wire, monkeypatch: pytest.MonkeyPatch) -> None:
    for stream in (sys.stdout, sys.stderr):
        monkeypatch.setattr(stream, 'isatty', lambda: True)
    api.reply(page(PRODUCT), page({'acctLv': '4', 'posMode': 'net_mode'}), page(), page(METRICS))

    async def invoke() -> None:
        async with OKX() as ex:
            with pytest.raises(InvalidRequestError):
                await ex.trade.place_order(
                    symbol=ID,
                    side='buy',
                    position_side='long',
                    margin_mode='cross',
                    order_type='market',
                    quantity='1',
                    precheck=True,
                    submit=True,
                )
            result = await ex.trade.place_order(
                symbol=ID,
                side='buy',
                position_side='long',
                margin_mode='cross',
                position_mode='one-way',
                order_type='market',
                quantity='1',
                precheck=True,
            )
            assert result.final['status'] == 'prechecked'
            assert result.final['accountLevel'] == '4'

    asyncio.run(invoke())
    assert api.body()['posSide'] == 'net'
    assert len(api.calls) == 4


@pytest.mark.parametrize('level', ['3', '4'])
def test_net_close_never_drops_reduce_only(api: Wire, level: str) -> None:
    api.reply(page(PRODUCT), page({'acctLv': level, 'posMode': 'net_mode'}))
    if level == '3':
        api.reply(
            page({'instId': ID, 'mgnMode': 'cross', 'posSide': 'net', 'pos': '1'}),
            page(),
            page(METRICS),
        )
    cmd = f'trade place-order --symbol {ID} --position-mode one-way --position-side long --side sell --quantity 1 --unit contract --order-type market --margin-mode cross --reduce-only'
    assert run(cmd, '--precheck') == (0 if level == '3' else 3)
    if level == '3':
        assert api.body()['reduceOnly'] is True
    else:
        assert len(api.calls) == 2
    assert not api.queue


@pytest.mark.parametrize(
    ('side', 'unit', 'trigger'), [('buy', 'quote', '--sl 95'), ('sell', 'base', '--tp 95')]
)
def test_cash_market_target(
    api: Wire, capsys: pytest.CaptureFixture[str], side: str, unit: str, trigger: str
) -> None:
    cmd = (
        spot.prefix('okx')
        + f'trade place-order --symbol BTC-USDT --side {side} --order-type market --unit {unit} --quantity 5 {trigger}'
    )
    api.reply(spot.product('okx'), spot.tick('okx'), page({'acctLv': '4'}), page(METRICS))
    assert run(cmd, '--precheck') == 0
    result = json.loads(capsys.readouterr().out)
    assert result['scope'] == 'cash'
    assert result['product'] == 'spot'
    assert result['quantityUnit'] == unit
    assert result['referenceLastPrice'] == '100'
    assert result['status'] == 'prechecked'
    assert result['submitted'] is False
    assert result['protectionVerified'] is False
    assert result['notEvaluated'] == ['banAmend']
    assert api.calls[-1][1].endswith('/trade/order-precheck')
    assert 'OK-ACCESS-SIGN' in api.calls[-1][2]
    payload = api.body()
    assert payload == result['order']
    assert payload['tgtCcy'] == unit + '_ccy'
    assert payload['tdMode'] == 'cash'
    assert payload['sz'] == '5'
    assert payload['side'] == side
    assert 'banAmend' not in payload
    assert 'clOrdId' not in payload
    assert payload['attachAlgoOrds'] == [
        {
            trigger[2:4] + 'TriggerPx': '95',
            trigger[2:4] + 'TriggerPxType': 'last',
            trigger[2:4] + 'OrdPx': '-1',
        }
    ]
    assert run(cmd, '') == 0
    assert json.loads(capsys.readouterr().out)['order']['banAmend'] is True


def test_cash_limit(api: Wire, monkeypatch: pytest.MonkeyPatch) -> None:
    for stream in (sys.stdout, sys.stderr):
        monkeypatch.setattr(stream, 'isatty', lambda: True)

    async def invoke() -> None:
        from votli import create_exchange

        async with create_exchange('okx', product='spot') as ex:
            result = await ex.trade.place_order(
                symbol='BTC-USDT',
                side='buy',
                order_type='limit',
                price='100',
                quantity='0.5',
                unit='base',
                post_only=True,
                precheck=True,
            )
            assert result.final['notEvaluated'] == []
            assert result.final['base'] == 'BTC'

    assert run(spot.place('okx') + ' --client-id custom', '--precheck') == 3
    assert not api.calls
    api.reply(spot.product('okx'), page({'acctLv': '3'}), page(METRICS))
    asyncio.run(invoke())
    assert api.body() == {
        'instId': 'BTC-USDT',
        'tdMode': 'cash',
        'side': 'buy',
        'ordType': 'post_only',
        'px': '100',
        'sz': '0.5',
    }


def test_cash_precheck_stops_before_private_access(api: Wire) -> None:
    assert run(spot.place('gate'), '--precheck') == 3
    assert not api.calls
    api.reply(spot.product('okx'))
    assert run(spot.place('okx').replace('100', '100.005'), '--precheck') == 1
    assert len(api.calls) == 1
    assert 'OK-ACCESS-KEY' not in api.calls[0][2]


def test_option_precheck(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    options.spec(api)
    api.reply(page({'acctLv': '4'}), page(), page(METRICS))
    assert run(options.order('okx').replace('isolated', 'cross'), '--precheck') == 0
    report = json.loads(capsys.readouterr().out)
    assert report['premiumCurrency'] == 'BTC'
    assert report['product'] == 'option'
    assert report['optionType'] == 'call'
    assert report['strikeCurrency'] == 'USD'
    assert report['status'] == 'prechecked'
    assert report['submitted'] is False
    assert api.body() == {
        'instId': options.OK,
        'tdMode': 'cross',
        'ordType': 'limit',
        'side': 'buy',
        'px': '0.1',
        'sz': '1',
    }
    assert api.calls[-1][1].endswith('/trade/order-precheck')


def test_option_close_requires_net_exposure(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    cmd = options.order('okx').replace('side buy', 'side sell')
    options.spec(api)
    api.reply(page({'acctLv': '3'}), page())
    assert run(cmd, '--precheck') == 1
    assert all(call[0] == 'GET' for call in api.calls)
    capsys.readouterr()
    options.spec(api)
    api.reply(page({'acctLv': '3'}), page(options.position('okx')), page(METRICS))
    assert run(cmd, '--precheck') == 0
    report = json.loads(capsys.readouterr().out)
    assert 'reverse' in report['warning']
    assert report['nativeReduceOnly'] is False
    assert 'reduceOnly' not in api.body()
    assert api.body()['side'] == 'sell'


def test_option_constraints(api: Wire) -> None:
    cmd = options.order('okx')
    assert run(cmd + ' --client-id custom', '--precheck') == 3
    assert not api.calls
    options.spec(api)
    assert run(cmd.replace('--price 0.1', '--price 0.100001'), '--precheck') == 1
    assert len(api.calls) == 2
    options.spec(api)
    api.reply(page({'acctLv': '3'}))
    assert run(cmd.replace('isolated', 'cross'), '--precheck') == 3
    assert all(call[0] == 'GET' for call in api.calls)
