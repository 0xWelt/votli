"""Only the CDE delivery series can enter the brokerage market route."""

import asyncio
import json
from decimal import Decimal
from typing import TYPE_CHECKING

import pytest

from votli import create_exchange

from tests.helpers import run
from tests.rest_helpers import Wire


if TYPE_CHECKING:
    from votli.core.values import Row
    from votli.products.derivatives.models import Instrument


PREFIX = '--venue coinbase --product usd_futures '
SYMBOL = 'BIT-25DEC99-CDE'
SYMBOL_FLAG = ' --symbol ' + SYMBOL
HOST = 'api.coinbase.com'
TERMS: Row = {
    'contract_code': 'BIT',
    'contract_root_unit': 'BTC',
    'venue': 'cde',
    'contract_expiry': '2099-12-25T16:00:00Z',
    'contract_expiry_type': 'EXPIRING',
    'risk_managed_by': 'MANAGED_BY_FCM',
    'funding_interval': None,
    'contract_size': '0.01',
    'open_interest': '1200',
}
SESSION: Row = {'is_session_open': True, 'session_state': 'FCM_TRADING_SESSION_STATE_OPEN'}
LISTING: Row = {
    'product_type': 'FUTURE',
    'product_id': SYMBOL,
    'product_venue': 'FCM',
    'quote_currency_id': 'USD',
    'base_currency_id': '',
    'view_only': True,
    'price_increment': '5',
    'quote_increment': '0.01',
    'base_increment': '1',
    'base_min_size': '1',
    'base_max_size': '200',
    'price': '50400',
    'is_disabled': False,
    'trading_disabled': False,
    'future_product_details': TERMS,
    'fcm_trading_session_details': SESSION,
}


def test_cde_catalog(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    api = Wire(monkeypatch, 'coinbase', HOST)
    perpetual = LISTING | {'future_product_details': TERMS | {'funding_interval': '3600s'}}
    api.reply(
        LISTING,
        {
            'products': [
                perpetual,
                LISTING | {'product_venue': 'DERIBIT'},
                LISTING | {'trading_disabled': True},
            ],
            'pagination': {'has_next': True},
        },
        {'products': [LISTING], 'pagination': {'has_next': False}},
    )

    async def get() -> Instrument:
        async with create_exchange('coinbase', product='usd_futures') as exchange:
            assert exchange.network().account is None
            return await exchange.market.get_instrument(SYMBOL)

    spec = asyncio.run(get())
    assert spec.base == 'BTC'
    assert spec.price_tick == 5
    assert spec.contract_size == Decimal('0.01')
    assert spec.quantity_unit == 'contract'
    assert run(PREFIX + 'market get-instruments', '') == 0
    out = json.loads(capsys.readouterr().out)
    assert out['exclusionReasons'] == {'product': 2, 'unavailable': 1}
    assert out['data'] == [spec.model_dump(mode='json')]
    assert out['data'][0]['view_only']
    assert api.params()['product_type'] == ['FUTURE']
    assert api.params()['offset'] == ['3']
    assert all(
        method == 'GET'
        and '/brokerage/market/products' in url
        and headers == {'Accept': 'application/json'}
        and not body
        for method, url, headers, body in api.calls
    )


@pytest.mark.parametrize(
    'terms',
    [
        {'venue': 'drb'},
        {'contract_code': 'ET'},
        {'contract_expiry_type': 'PERPETUAL'},
        {'contract_expiry': '2089-12-30T16:00:00Z'},
        {'funding_interval': '3600s'},
        {'funding_rate': '0.0001'},
        {'contract_root_unit': ''},
        {'contract_size': '0'},
        {'risk_managed_by': 'MANAGED_BY_INTX'},
    ],
)
def test_wrong_terms(monkeypatch: pytest.MonkeyPatch, terms: Row) -> None:
    api = Wire(monkeypatch, 'coinbase', HOST)
    api.reply(LISTING | {'future_product_details': TERMS | terms})
    assert run(PREFIX + 'market get-order-book' + SYMBOL_FLAG, '') == 1
    assert len(api.calls) == 1


@pytest.mark.parametrize(
    'change',
    [
        {'product_id': 'BIT-25DEC98-CDE'},
        {'product_type': 'SPOT'},
        {'quote_currency_id': 'USDC'},
        {'is_disabled': True},
        {'view_only': None},
        {'base_increment': '0.01'},
        {'fcm_trading_session_details': SESSION | {'is_session_open': False}},
        {'price': ''},
    ],
)
def test_reject_ticker(monkeypatch: pytest.MonkeyPatch, change: Row) -> None:
    api = Wire(monkeypatch, 'coinbase', HOST)
    api.reply(LISTING | change)
    assert run(PREFIX + 'market get-ticker' + SYMBOL_FLAG, '') == 1


def test_closed_and_view_only(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    api = Wire(monkeypatch, 'coinbase', HOST)
    closed = {'is_session_open': False, 'session_state': 'FCM_TRADING_SESSION_STATE_CLOSE'}
    api.reply(LISTING | {'fcm_trading_session_details': closed}, LISTING)
    assert run(PREFIX + 'market get-ticker' + SYMBOL_FLAG, '') == 0
    assert json.loads(capsys.readouterr().out)['data'] == [
        {'lastPrice': '50400', 'session': 'CLOSE', 'viewOnly': True}
    ]
    assert run(PREFIX + 'market get-open-interest' + SYMBOL_FLAG, '') == 0
    point = json.loads(capsys.readouterr().out)['data'][0]
    assert point['openInterest'] == '1200'
    assert point['timestamp'] is None
    assert run(PREFIX + 'account get-balance', '') == 3
    assert run(PREFIX + 'trade place-order') == 3
    with pytest.raises(SystemExit):
        run(PREFIX + 'market get-ticker --symbol BTC-USD', '')
    assert len(api.calls) == 2


def test_trades(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    api = Wire(monkeypatch, 'coinbase', HOST)
    trade = {
        'product_id': SYMBOL,
        'trade_id': '123',
        'exchange': 'cde',
        'price': '50500',
        'size': '2',
        'side': 'BUY',
        'time': '2026-11-04T12:23:14Z',
    }
    api.reply(LISTING, {'trades': [trade]}, LISTING, {'trades': [trade | {'exchange': 'drb'}]})
    cmd = PREFIX + 'market get-recent-trades' + SYMBOL_FLAG
    assert run(cmd, '') == 0
    data = json.loads(capsys.readouterr().out)
    assert data['quantityUnit'] == 'contract'
    assert data['data'][0]['takerSide'] == 'sell'
    assert run(cmd, '') == 1
