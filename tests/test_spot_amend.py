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
