"""Test both signing algorithms with disposable API keys and intercepted REST calls."""

import base64
import json
import sys
from typing import TYPE_CHECKING

import pytest
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ed25519, padding, rsa

from votli.auth import profiles
from votli.core import transport

from tests.helpers import run
from tests.test_kalshi import KEY, PREFIX, SYMBOL, connect


if TYPE_CHECKING:
    from votli.core.values import Row

    from tests.rest_helpers import Wire


SCOPE = KEY + ' --subaccount 2'
PERMISSION = PREFIX + 'account get-permissions'
BALANCE = PREFIX + 'account get-balance --subaccount 2 --exchange-index 3'
OPEN = PREFIX + 'trade get-open-orders' + SCOPE
OID = 'd38ac21d-8a54-45d3-aed7-cedc42fc9fc2'
ORDER = PREFIX + 'trade get-order' + SCOPE + ' --order-id ' + OID
POSITIONS = PREFIX + 'account get-positions' + SCOPE
SETTLED = PREFIX + 'account get-position-history' + SCOPE
FILLS = PREFIX + 'trade get-fills' + SCOPE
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
POS = {'ticker': SYMBOL, 'position_fp': '-2.75', 'exchange_index': 2, 'extra': 'private'}
FILL = LIVE | {'market_ticker': SYMBOL, 'fill_id': 'f1', 'count_fp': '5.50', 'fee_cost': '0.0150'}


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


@pytest.fixture
def api(monkeypatch: pytest.MonkeyPatch) -> Wire:
    api = connect(monkeypatch)
    login()
    return api


@pytest.mark.parametrize('use_rsa', [False, True])
def test_verify(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], *, use_rsa: bool
) -> None:
    api = connect(monkeypatch)
    public = login(use_rsa=use_rsa)
    api.reply(
        {
            'balance_dollars': '37.2500',
            'balance_breakdown': [{'balance_dollars': '12345'}],
            'extra': 'private',
        }
    )
    assert run(BALANCE, '') == 0
    method, url, headers, body = api.calls[-1]
    assert method == 'GET'
    assert not body
    assert url.startswith('https://external-api-read.kalshi.com/trade-api/v2/portfolio/balance?')
    assert api.params() == {'subaccount': ['2'], 'exchange_index': ['3']}
    stamp = headers['KALSHI-ACCESS-TIMESTAMP']
    assert len(stamp) == 13
    assert headers['KALSHI-ACCESS-KEY'] == 'fake-id'
    material = (stamp + 'GET/trade-api/v2/portfolio/balance').encode()
    sig = base64.b64decode(headers['KALSHI-ACCESS-SIGNATURE'])
    if isinstance(public, rsa.RSAPublicKey):
        public.verify(
            sig,
            material,
            padding.PSS(mgf=padding.MGF1(hashes.SHA256()), salt_length=32),
            hashes.SHA256(),
        )
    else:
        public.verify(sig, material)
    out = capsys.readouterr().out
    assert json.loads(out)['balance_dollars'] == '37.2500'
    for hidden in ['12345', 'fake-id', 'private', headers['KALSHI-ACCESS-SIGNATURE']]:
        assert hidden not in out


def test_permissions(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    api.reply(
        {
            'api_keys': [
                {'api_key_id': 'private', 'scopes': ['other']},
                {
                    'api_key_id': 'fake-id',
                    'key_type': 'ed25519',
                    'scopes': ['read', 'write::trade'],
                    'subaccount': 2,
                },
            ]
        }
    )
    assert run(PERMISSION, '') == 0
    out = capsys.readouterr().out
    assert 'fake-id' not in out
    assert 'private' not in out
    assert json.loads(out)['scopes'] == ['read', 'write::trade']


def test_positions(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    api.reply(
        {'market_positions': [POS], 'cursor': 'abc'},
        {'market_positions': [], 'event_positions': [{'extra': 'private'}]},
        {'market_positions': [POS]},
        {
            'settlements': [
                {
                    'ticker': SYMBOL,
                    'market_result': 'scalar',
                    'revenue_dollars': '2.55',
                    'value_dollars': '0.5000',
                }
            ]
        },
    )
    assert run(POSITIONS, '') == 0
    result = json.loads(capsys.readouterr().out)
    assert result['data'][0]['position_fp'] == '-2.75'
    assert result['nextCursor'] == 'abc'
    assert api.params()['count_filter'] == ['position']
    assert run(SETTLED, '') == 0
    assert api.params()['settlement_status'] == ['settled']
    assert json.loads(capsys.readouterr().out)['data'] == []
    assert run(SETTLED + ' --source historical', '') == 0
    assert '/historical/positions?' in api.calls[-1][1]
    assert run(PREFIX + 'account get-settlements' + SCOPE, '') == 0
    out = capsys.readouterr().out
    assert 'private' not in out
    assert '2.55' in out


def test_orders(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    api.reply(
        {'order': LIVE},
        {'orders': [LIVE], 'cursor': 'next'},
        {'orders': []},
        transport.Response(404, b'{}'),
    )
    assert run(ORDER, '') == 0
    out = capsys.readouterr().out
    assert 'private' not in out
    assert json.loads(out)['book_side'] == 'ask'
    assert run(OPEN + ' --cursor last', '') == 0
    assert api.params()['status'] == ['resting']
    assert api.params()['cursor'] == ['last']
    assert json.loads(capsys.readouterr().out)['nextCursor'] == 'next'
    assert run(PREFIX + 'trade get-order-history' + SCOPE + ' --source historical', '') == 0
    assert '/historical/orders?' in api.calls[-1][1]
    assert run(ORDER, '') == 6


def test_fills(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    api.reply({'fills': [FILL]}, {'fills': [FILL]})
    assert run(FILLS + ' --order-id ' + OID, '') == 0
    assert api.params()['order_id'] == [OID]
    result = json.loads(capsys.readouterr().out)
    assert result['data'][0]['count_fp'] == '5.50'
    assert run(PREFIX + 'trade get-fill-history' + SCOPE, '') == 0
    assert '/historical/fills?' in api.calls[-1][1]


@pytest.mark.parametrize(
    ('cmd', 'response'),
    [
        (ORDER, {'order': LIVE | {'ticker': 'OTHER'}}),
        (ORDER, {'order': LIVE | {'subaccount_number': 1}}),
        (ORDER, {'order': LIVE | {'outcome_side': 'yes'}}),
        (ORDER, {'order': LIVE | {'remaining_count_fp': '10'}}),
        (ORDER, {'order': LIVE | {'order_id': 'wrong'}}),
        (OPEN, {'orders': [LIVE, LIVE]}),
        (FILLS, {'fills': [FILL | {'market_ticker': 'other'}]}),
        (PERMISSION, {'api_keys': []}),
        (POSITIONS, {'market_positions': [POS | {'ticker': 'other'}]}),
    ],
)
def test_mismatch(api: Wire, cmd: str, response: Row) -> None:
    api.reply(response)
    assert run(cmd, '') != 0


def test_no_key(monkeypatch: pytest.MonkeyPatch) -> None:
    api = connect(monkeypatch)
    assert run(BALANCE, '') != 0
    api.login()
    assert run(OPEN, '') != 0
    login()
    monkeypatch.setattr(sys.stdin, 'isatty', lambda: False)
    assert run(FILLS, '') != 0
    assert not api.calls
