"""Isolate Kraken's two linear product families from cash and private calls."""

import asyncio
import json
from typing import TYPE_CHECKING

import pytest

from votli import create_exchange

from tests.helpers import run
from tests.rest_helpers import Wire


if TYPE_CHECKING:
    from votli.core.values import Row
    from votli.products.derivatives.models import Instrument


HOST = 'futures.kraken.com'
PERP = '--venue kraken --product usd_perpetual '
DATED = '--venue kraken --product usd_futures '
PF = 'PF_XBTUSD'
FF = 'FF_XBTUSD_991225'
STAMP = '2027-01-01T10:15:21.123456789Z'
SUCCESS = {'result': 'success', 'serverTime': STAMP}
SPEC: Row = {
    'symbol': PF,
    'type': 'flexible_futures',
    'base': 'BTC',
    'quote': 'USD',
    'pair': 'BTC:USD',
    'contractSize': 1,
    'tickSize': 0.1,
    'contractValueTradePrecision': 4,
    'tradeable': True,
    'suspended': False,
    'isExpired': False,
    'postOnly': False,
    'tradfi': False,
    'mtf': True,
}
DELIVERY = SPEC | {'symbol': FF, 'lastTradingTime': '2099-12-25T08:00:00Z'}
ALL = SUCCESS | {'instruments': [SPEC, DELIVERY]}
TICK: Row = {
    'symbol': PF,
    'pair': 'XBT:USD',
    'tag': 'perpetual',
    'suspended': False,
    'markPrice': 125,
    'indexPrice': 130,
    'bid': 119,
    'ask': 121,
    'last': 120,
    'lastTime': STAMP,
    'openInterest': 4.1,
}


@pytest.mark.parametrize(('prefix', 'symbol'), [(PERP, PF), (DATED, FF)])
def test_contract(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], prefix: str, symbol: str
) -> None:
    api = Wire(monkeypatch, 'kraken', HOST)
    api.reply(ALL, ALL)

    async def get() -> Instrument:
        async with create_exchange(
            'kraken', product='usd_perpetual' if symbol == PF else 'usd_futures'
        ) as exchange:
            assert exchange.network().account is None
            assert exchange.network().hosts == {HOST}
            return await exchange.market.get_instrument(symbol)

    spec = asyncio.run(get())
    assert spec.contract_value_currency == spec.base == 'BTC'
    assert spec.quantity_unit == 'contract'
    assert spec.quote == spec.settle == 'USD'
    assert (spec.expires_at is not None) == (symbol == FF)
    assert run(prefix + 'market get-instruments --base BTC', '') == 0
    result = json.loads(capsys.readouterr().out)
    assert result['data'] == [spec.model_dump(mode='json')]
    assert result['data'][0]['step'] == '0.0001'
    assert result['exclusionReasons'] == {'product': 1}
    assert all(
        method == 'GET'
        and url.endswith('/derivatives/api/v3/instruments')
        and headers == {'Accept': 'application/json'}
        and not body
        for method, url, headers, body in api.calls
    )
    assert run(prefix + 'account get-balance', '') == 3
    assert run(prefix + 'trade place-order') == 3
    assert run(prefix + 'market get-recent-trades --symbol ' + symbol + ' --limit 101', '') == 3
    with pytest.raises(SystemExit):
        run(prefix + 'market get-instrument --symbol ' + (PF if symbol == FF else FF), '')
    assert len(api.calls) == 2


@pytest.mark.parametrize(
    'bad',
    [
        {'suspended': True},
        {'tradeable': False},
        {'isExpired': True},
        {'lastTradingTime': '2099-12-24T01:00:00Z'},
        {'lastTradingTime': '2099-12-25T08:00:00'},
        {'contractSize': 2},
        {'contractValueTradePrecision': True},
        {'base': 'ETH'},
        {'quote': 'EUR'},
        {'pair': 'XBT:USD'},
        {'type': 'futures_inverse'},
        {'tradfi': None},
    ],
)
def test_wrong_series(monkeypatch: pytest.MonkeyPatch, bad: Row) -> None:
    api = Wire(monkeypatch, 'kraken', HOST)
    api.reply(SUCCESS | {'instruments': [DELIVERY | bad]})
    assert run(DATED + 'market get-order-book --symbol ' + FF, '') == 1
    assert len(api.calls) == 1


def test_negative_lot(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    api = Wire(monkeypatch, 'kraken', HOST)
    api.reply(
        SUCCESS
        | {
            'instruments': [
                SPEC
                | {
                    'symbol': 'PF_PEPEUSD',
                    'base': 'PEPE',
                    'pair': 'PEPE:USD',
                    'contractValueTradePrecision': -3,
                    'tickSize': 1e-10,
                }
            ]
        }
    )
    assert run(PERP + 'market get-instrument --symbol PF_PEPEUSD', '') == 0
    assert json.loads(capsys.readouterr().out)['minimum'] == '1000'


@pytest.mark.parametrize(
    ('action', 'field', 'value'),
    [
        ('ticker', 'last', '120'),
        ('mark-price', 'price', '125'),
        ('index-price', 'price', '130'),
        ('open-interest', 'openInterest', '4.1'),
    ],
)
def test_prices(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    action: str,
    field: str,
    value: str,
) -> None:
    api = Wire(monkeypatch, 'kraken', HOST)
    cmd = PERP + 'market get-' + action + ' --symbol ' + PF
    api.reply(ALL, SUCCESS | {'ticker': TICK}, ALL, SUCCESS | {'ticker': TICK | {'tag': 'month'}})
    assert run(cmd, '') == 0
    assert json.loads(capsys.readouterr().out)['data'][0][field] == value
    assert api.calls[-1][1].endswith('/tickers/PF_XBTUSD')
    assert run(cmd, '') == 1


@pytest.mark.parametrize('bids', [[[11, 1], [12, 2]], [[12, 2], [11, 1]]])
def test_top_bid(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], bids: list[list[int]]
) -> None:
    api = Wire(monkeypatch, 'kraken', HOST)
    cmd = DATED + 'market get-order-book --symbol ' + FF + ' --limit 1'
    api.reply(
        ALL,
        SUCCESS | {'orderBook': {'bids': bids, 'asks': [[13, 2], [14, 4]]}},
        ALL,
        SUCCESS | {'orderBook': {'bids': [[13, 1], [12, 2], [12, 1]], 'asks': []}},
    )
    assert run(cmd, '') == 0
    assert json.loads(capsys.readouterr().out)['bids'] == [{'price': '12', 'quantity': '2'}]
    assert api.params() == {'symbol': [FF]}
    assert run(cmd, '') == 1


def test_print_ids(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    api = Wire(monkeypatch, 'kraken', HOST)
    leg = {
        'price': 42,
        'size': 1,
        'time': STAMP,
        'side': 'buy',
        'trade_id': 1,
        'sequence_id': '999',
    }
    cmd = PERP + 'market get-recent-trades --symbol ' + PF + ' --limit 1'
    api.reply(
        ALL,
        SUCCESS | {'history': [leg, leg | {'sequence_id': '1000'}]},
        ALL,
        SUCCESS | {'history': [leg, leg]},
    )
    assert run(cmd, '') == 0
    assert json.loads(capsys.readouterr().out)['data'][0]['tradeId'] == '1000'
    assert api.params() == {'symbol': [PF]}
    assert run(cmd, '') == 1
