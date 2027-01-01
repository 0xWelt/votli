from typing import TYPE_CHECKING

from tests.rest_helpers import Wire


if TYPE_CHECKING:
    import pytest

    from votli.core.values import Row

PREFIX = '--venue forecastex --product prediction '
KEY = ' --symbol 409'
DETAIL: Row = {
    'conid_yes': 409,
    'conid_no': 410,
    'side': 'Y',
    'strike': 2,
    'strike_label': 'Cold',
    'expiration': '20301218',
    'exchange': 'FORECASTX',
    'symbol': 'RWT',
    'underlying_conid': 206,
    'measured_period': 'Dec30',
    'question': 'Will it freeze in December?',
    'market_name': 'Regional Weather',
}
RULES: Row = {
    'product_code': 'RWT',
    'market_name': 'Regional Weather',
    'measured_period': 'Dec30',
    'threshold': 'Cold',
    'asset_class': 'OPT',
    'price_increment': '$0.01',
    'payout': '$1.00',
    'last_trade_time': 1923840000,
    'payout_time': 1923850000,
    'source_agency': 'Bureau',
}


def connect(monkeypatch: pytest.MonkeyPatch) -> Wire:
    return Wire(monkeypatch, 'forecastex', 'api.ibkr.com')


def login(monkeypatch: pytest.MonkeyPatch) -> Wire:
    api = connect(monkeypatch)
    api.login()
    return api


ACC = ' --account U101'
STATUS: Row = {'authenticated': True, 'connected': True, 'competing': False, 'MAC': 'SENSITIVE'}
INFO: Row = {
    'accounts': ['U101', 'U102'],
    'selectedAccount': 'U101',
    'isPaper': False,
    'acctProps': {'U101': {'allowCustomerTime': False}},
    'sessionId': 'SENSITIVE',
    'allowFeatures': {'allowEventContract': True, 'allowEventTrading': True, 'showGFIS': True},
}
TRADE = PREFIX + 'trade '
REPORT: Row = {
    'order_id': '89',
    'conid': 409,
    'account': 'U101',
    'listing_exchange': 'FORECASTX',
    'side': 'B',
    'order_status': 'Submitted',
    'total_size': '5.0',
    'cum_fill': '2.0',
    'cannot_cancel_order': False,
    'order_type': 'LIMIT',
    'tif': 'DAY',
    'server_id': 'private',
}
