"""Cash limit amendments. Intercept all requests including unknown write outcomes."""

import asyncio
import json
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

import pytest

from votli import create_exchange
from votli.exchanges.bitget.spot import BitgetSpot
from votli.products.spot.base import Spot

from tests.fixtures import kucoin as ku
from tests.fixtures import spot as fx
from tests.helpers import run
from tests.rest_helpers import Wire


if TYPE_CHECKING:
    from votli.core.values import Row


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
            assert isinstance(ex, Spot)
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


def test_no_emulation(monkeypatch: pytest.MonkeyPatch) -> None:
    api = Wire(monkeypatch, 'mexc', 'api.mexc.com')
    assert (
        run(
            '--venue mexc --product spot trade amend-order --symbol BTCUSDT --order-id A1 --price 100'
        )
        == 3
    )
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
    assert run(BN_CHANGE) == (3 if 'orderListId' in changes else 1)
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


@pytest.mark.parametrize('venue', ['kucoin', 'bitget'])
@pytest.mark.parametrize(
    'case', ['success', 'timeout', 'missing', 'unchanged', 'wrong_client', 'partial']
)
def test_native_replacement(
    monkeypatch: pytest.MonkeyPatch, venue: str, case: str, capsys: pytest.CaptureFixture[str]
) -> None:
    if venue == 'kucoin':
        api = Wire(monkeypatch, venue, 'api.kucoin.com')
        api.login()
        api.reply(
            ku.good(ku.SPOT),
            ku.good(ku.SO | {'price': '100', 'tradeType': 'TRADE', 'dealSize': '0.1'}),
        )
        data = {
            'newOrderId': 'A1' if case == 'unchanged' else 'A2',
            'clientOid': 'other' if case == 'wrong_client' else 'ABC123',
        }
        reply = (
            ku.good({} if case == 'missing' else data) if case != 'partial' else {'code': '500000'}
        )
        old, new = 'A1', 'A2'
        args = ku.S + 'trade amend-order --symbol BTC-USDT --order-id A1'
    else:
        monkeypatch.setattr(BitgetSpot, 'new_id', staticmethod(lambda: 'clientnew'))
        api = Wire(monkeypatch, venue, fx.ORIGINS[venue])
        api.login()
        api.reply(
            fx.product(venue),
            fx.listing(
                venue, fx.record(venue) | {'force': 'gtc', 'baseVolume': '0.1'}, detail=True
            ),
        )
        data = {
            'orderId': '123' if case == 'unchanged' else '456',
            'success': 'failure' if case == 'partial' else 'success',
            'clientOid': 'other' if case == 'wrong_client' else 'clientnew',
        }
        reply = fx.bitget({} if case == 'missing' else data)
        old, new = '123', '456'
        args = command('bitget')
    api.reply(TimeoutError() if case == 'timeout' else reply)
    assert run(args + ' --unit base --quantity 0.3 --price 101') == (0 if case == 'success' else 6)
    report = json.loads(capsys.readouterr().out)
    assert report['events'][0]['amendReplacesOrder'] is True
    assert report['originalLookup'].endswith('--order-id ' + old)
    if case == 'success':
        assert report['lookup'].endswith('--order-id ' + new)
        assert report['ordId'] == new
    else:
        assert report['status'] == 'unknown'
        assert report['ordId'] is None
        assert '--client-id ' in report['lookup']
    assert [m for m, *_ in api.calls] == ['GET', 'GET', 'POST']
    if venue == 'kucoin':
        assert urlsplit(api.calls[-1][1]).path == '/api/v1/hf/orders/alter'
        assert api.body() == {
            'symbol': 'BTC-USDT',
            'orderId': 'A1',
            'newSize': '0.3',
            'newPrice': '101',
        }
    else:
        assert urlsplit(api.calls[-1][1]).path == '/api/v2/spot/trade/cancel-replace-order'
        assert api.body() == {
            'symbol': 'BTCUSDT',
            'orderId': '123',
            'newClientOid': 'clientnew',
            'size': '0.3',
            'price': '101',
        }


@pytest.mark.parametrize(
    'changes',
    [{'force': 'post_only'}, {'presetStopLossPrice': '88'}, {'presetTakeProfitPrice': '120'}],
)
def test_replacement_cannot_drop_terms(monkeypatch: pytest.MonkeyPatch, changes: Row) -> None:
    api = Wire(monkeypatch, 'bitget', fx.ORIGINS['bitget'])
    api.login()
    api.reply(
        fx.product('bitget'),
        fx.listing('bitget', fx.record('bitget') | {'force': 'gtc'} | changes, detail=True),
    )
    assert run(command('bitget') + ' --unit base --quantity 0.3 --price 101') == 1
    assert len(api.calls) == 2


def test_replace_preview(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    api = Wire(monkeypatch, 'kucoin', 'api.kucoin.com')
    assert run(ku.S + 'trade amend-order --symbol BTC-USDT --order-id A1 --price 101', '') == 0
    plan = json.loads(capsys.readouterr().out)
    assert plan['amendReplacesOrder'] is True
    assert 'canceled' in plan['warning']
    assert 'newSize' not in plan['amendment']
    assert not api.calls
