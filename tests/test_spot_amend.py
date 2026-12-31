"""Cash limit amendments. Intercept all requests including unknown write outcomes."""

import asyncio
import json
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

import pytest

from votli import create_exchange

from tests import spot_fixtures as fx
from tests.helpers import run
from tests.rest_helpers import Wire


if TYPE_CHECKING:
    from votli.cex.common import Row


@pytest.fixture(params=['okx', 'bybit'])
def api(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> Wire:
    return Wire(monkeypatch, request.param, fx.ORIGINS[request.param])


def command(v: str) -> str:
    return fx.prefix(v) + f'trade amend-order --symbol {fx.SYMBOLS[v]} --order-id 123'


def current(v: str) -> Row:
    return fx.record(v) | (
        {'side': 'buy', 'state': 'partially_filled', 'accFillSz': '0.2'}
        if v == 'okx'
        else {'timeInForce': 'GTC', 'orderStatus': 'PartiallyFilled', 'cumExecQty': '0.2'}
    )


def test_amend_preview(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    v = api.venue
    assert run(command(v) + ' --price 99', '') == 0
    preview = json.loads(capsys.readouterr().out)
    assert preview['status'] == 'preview'
    assert preview['newTotal'] is None
    assert 'qty' not in preview['amendment']
    assert 'newSz' not in preview['amendment']
    assert not api.calls
    api.reply(fx.product(v))
    assert run(command(v) + ' --quantity 0.4 --unit base', '--check') == 0
    assert len(api.calls) == 1


def test_amend_sdk(api: Wire) -> None:
    async def preview() -> None:
        async with create_exchange(api.venue, product='spot') as ex:
            result = await ex.trade.amend_order(
                symbol=fx.SYMBOLS[api.venue], order_id='123', quantity='0.4', unit='base'
            )
            assert result.final['quantityUnit'] == 'base'
            assert result.final['newTotal'] == '0.4'

    asyncio.run(preview())
    assert not api.calls


@pytest.mark.parametrize('case', ['accepted', 'timeout', 'wrong'])
def test_amend_once(api: Wire, case: str, capsys: pytest.CaptureFixture[str]) -> None:
    v = api.venue
    api.login()
    wrong = fx.okx({'ordId': '124', 'sCode': '0'}) if v == 'okx' else fx.bybit({'orderId': '124'})
    api.reply(
        fx.product(v),
        fx.listing(v, current(v), detail=True),
        {'accepted': fx.ack(v), 'timeout': TimeoutError(), 'wrong': wrong}[case],
    )
    assert run(command(v) + ' --price 99 --quantity 0.3 --unit base') == (
        0 if case == 'accepted' else 6
    )
    out = capsys.readouterr().out
    assert 'sensitive' not in out
    receipt = json.loads(out)
    assert receipt['status'] == ('accepted' if case == 'accepted' else 'unknown')
    assert (
        receipt['lookup']
        == 'vt ' + fx.prefix(v) + 'trade get-order --symbol ' + fx.SYMBOLS[v] + ' --order-id 123'
    )
    assert [m for m, *_ in api.calls] == ['GET', 'GET', 'POST']
    if v == 'okx':
        assert urlsplit(api.calls[-1][1]).path == '/api/v5/trade/amend-order'
        assert api.body() == {
            'instId': 'BTC-USDT',
            'ordId': '123',
            'newSz': '0.3',
            'newPx': '99',
            'cxlOnFail': False,
        }
    else:
        assert urlsplit(api.calls[-1][1]).path == '/v5/order/amend'
        assert api.body() == {
            'category': 'spot',
            'symbol': 'BTCUSDT',
            'orderId': '123',
            'qty': '0.3',
            'price': '99',
        }


@pytest.mark.parametrize('case', ['filled', 'different', 'too_small', 'market', 'foreign'])
def test_no_implicit_cancel(api: Wire, case: str) -> None:
    v = api.venue
    api.login()
    changes = {
        'filled': {'state': 'filled', 'orderStatus': 'Filled'},
        'different': {'ordId': '124', 'orderId': '124'},
        'market': {
            'ordType': 'market',
            'orderType': 'Market',
            'tgtCcy': 'base_ccy',
            'marketUnit': 'baseCoin',
        },
        'too_small': {},
        'foreign': {'tdMode': 'cross', 'isLeverage': '1'},
    }
    api.reply(fx.product(v), fx.listing(v, current(v) | changes[case], detail=True))
    assert (
        run(command(v) + ' --unit base --quantity ' + ('0.2' if case == 'too_small' else '0.3'))
        == 1
    )
    assert [m for m, *_ in api.calls] == ['GET', 'GET']


@pytest.mark.parametrize('args', ['', ' --price 0', ' --quantity 0.1'])
def test_invalid_edits(api: Wire, args: str) -> None:
    with pytest.raises(SystemExit):
        run(command(api.venue) + args, '')
    assert not api.calls


def test_off_grid(api: Wire) -> None:
    api.reply(fx.product(api.venue))
    assert run(command(api.venue) + ' --price 99.0000001', '--check') == 1
    assert len(api.calls) == 1


def test_no_replace(monkeypatch: pytest.MonkeyPatch) -> None:
    api = Wire(monkeypatch, 'bitget', fx.ORIGINS['bitget'])
    assert run(command('bitget') + ' --price 100') == 3
    assert not api.calls


def bn_pair() -> object:
    return fx.catalog('binance', fx.SPECS['binance'] | {'amendAllowed': True})


def bn_order() -> Row:
    return fx.record('binance') | {
        'orderListId': -1,
        'executedQty': '0.15',
        'status': 'PARTIALLY_FILLED',
    }


BN_CHANGE = command('binance') + ' --quantity 0.3 --unit base'


@pytest.mark.parametrize(
    'case', ['accept', 'timeout', 'wrong_id', 'mixed_qty', 'other_client', 'missing']
)
def test_native_reduction(
    monkeypatch: pytest.MonkeyPatch, case: str, capsys: pytest.CaptureFixture[str]
) -> None:
    api = Wire(monkeypatch, 'binance', 'api.binance.com')
    api.login()
    updated = bn_order() | {'qty': '0.30', 'origClientOrderId': fx.NATIVE['binance']}
    delta = {
        'wrong_id': {'orderId': 124},
        'mixed_qty': {'qty': '0.35'},
        'other_client': {'clientOrderId': 'other'},
    }
    data = {'amendedOrder': updated | delta.get(case, {}), 'executionId': 1}
    api.reply(
        bn_pair(),
        bn_order(),
        TimeoutError() if case == 'timeout' else {} if case == 'missing' else data,
    )
    assert run(BN_CHANGE) == (0 if case == 'accept' else 6)
    report = json.loads(capsys.readouterr().out)
    assert report['lookup'].endswith('--order-id 123')
    assert report['events'][0]['amendment']['newQty'] == '0.3'
    assert [m for m, *_ in api.calls] == ['GET', 'GET', 'PUT']
    assert urlsplit(api.calls[-1][1]).path == '/api/v3/order/amend/keepPriority'
    assert api.params()['newQty'] == ['0.3']
    assert api.params()['newClientOrderId'] == [fx.NATIVE['binance']]
    assert 'price' not in api.params()


@pytest.mark.parametrize(
    'changes',
    [{'origQty': '0.3'}, {'origQty': '0.28'}, {'orderListId': 42}, {'type': 'STOP_LOSS_LIMIT'}],
)
def test_bn_not_single_reduction(monkeypatch: pytest.MonkeyPatch, changes: Row) -> None:
    api = Wire(monkeypatch, 'binance', 'api.binance.com')
    api.login()
    api.reply(bn_pair(), bn_order() | changes)
    assert run(BN_CHANGE) == 1
    assert len(api.calls) == 2


def test_no_amendment_fallback(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    api = Wire(monkeypatch, 'binance', 'api.binance.com')
    assert run(fx.prefix('binance') + 'capabilities', '') == 0
    caps = json.loads(capsys.readouterr().out)['venues']['binance']
    assert caps['amendReductionOnly'] is True
    assert run(BN_CHANGE + ' --price 80') == 3
    assert not api.calls
    api.reply(fx.product('binance'))
    assert run(BN_CHANGE, '--check') == 3
    assert len(api.calls) == 1


@pytest.mark.parametrize(
    'changes',
    [
        {},
        {'id': '124'},
        {'account': 'unified'},
        {'price': '100'},
        {'amount': '0.4'},
        {'status': 'cancelled'},
    ],
)
def test_gate_patch(monkeypatch: pytest.MonkeyPatch, changes: Row) -> None:
    api = Wire(monkeypatch, 'gate', fx.ORIGINS['gate'])
    api.login()
    original = fx.record('gate') | {'filled_amount': '0.1'}
    api.reply(fx.product('gate'), original, original | {'amount': '0.3', 'price': '99'} | changes)
    assert run(command('gate') + ' --price 99 --quantity 0.3 --unit base') == (6 if changes else 0)
    assert [m for m, *_ in api.calls] == ['GET', 'GET', 'PATCH']
    assert urlsplit(api.calls[-1][1]).path == '/api/v4/spot/orders/123'
    assert api.body() == {
        'currency_pair': 'BTC_USDT',
        'account': 'spot',
        'price': '99',
        'amount': '0.3',
        'action_mode': 'FULL',
    }
