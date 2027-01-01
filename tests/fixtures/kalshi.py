from typing import TYPE_CHECKING

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ed25519, rsa

from votli.auth import profiles

from tests.rest_helpers import Wire


if TYPE_CHECKING:
    import pytest

    from votli.core.values import Row

PREFIX = '--venue kalshi --product prediction '
SYMBOL = 'KXEXAMPLE-27JAN01-T60.5'
EVENT = 'KXEXAMPLE-27JAN01'
KEY = ' --symbol ' + SYMBOL
DATA: Row = {
    'ticker': SYMBOL,
    'event_ticker': EVENT,
    'title': 'Will the threshold be exceeded?',
    'status': 'active',
    'market_type': 'binary',
    'notional_value_dollars': '1.0000',
    'exchange_index': 2,
    'yes_sub_title': 'Above',
    'no_sub_title': 'Above',
    'close_time': '2032-01-01T00:00:00Z',
    'can_close_early': True,
    'result': '',
    'rules_primary': 'Test rules',
    'settlement_bounds_type': 'default',
    'price_ranges': [
        {'start': '0.0000', 'end': '0.1000', 'step': '0.0020'},
        {'start': '0.1000', 'end': '1.0000', 'step': '0.0100'},
    ],
    'yes_bid_dollars': '0.6100',
    'yes_ask_dollars': '0.7900',
    'no_bid_dollars': '0.2100',
    'no_ask_dollars': '0.3900',
    'last_price_dollars': '0.6500',
    'open_interest_fp': '12.25',
}
ONE = {'market': DATA}


def connect(monkeypatch: pytest.MonkeyPatch) -> Wire:
    return Wire(monkeypatch, 'kalshi', 'external-api-read.kalshi.com', 'external-api.kalshi.com')


SCOPE = KEY + ' --subaccount 2'
OID = 'd38ac21d-8a54-45d3-aed7-cedc42fc9fc2'
LIVE: Row = {
    'ticker': SYMBOL,
    'order_id': OID,
    'client_order_id': 'test',
    'status': 'resting',
    'outcome_side': 'no',
    'book_side': 'ask',
    'initial_count_fp': '8.00',
    'remaining_count_fp': '2.50',
    'fill_count_fp': '5.50',
    'yes_price_dollars': '0.5200',
    'no_price_dollars': '0.4800',
    'subaccount_number': 2,
    'exchange_index': 2,
    'user_id': 'private',
}


def login(*, use_rsa: bool = False) -> ed25519.Ed25519PublicKey | rsa.RSAPublicKey:
    key = (
        rsa.generate_private_key(public_exponent=65537, key_size=2048)
        if use_rsa
        else ed25519.Ed25519PrivateKey.generate()
    )
    raw = key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.TraditionalOpenSSL
        if use_rsa
        else serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )
    profiles.save('kalshi', lambda: ('fake-id', raw.decode().replace('\n', '\\n')))
    return key.public_key()
