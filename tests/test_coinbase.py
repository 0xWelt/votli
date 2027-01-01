"""Coinbase Advanced Trade signatures and order identity with ephemeral test keys."""

import asyncio
import json
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock
from urllib.parse import urlsplit

import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec

from votli import UnsupportedError, create_exchange
from votli.auth import profiles
from votli.exchanges.coinbase.spot import CoinbaseSpot
from votli.products.spot import records

from tests.helpers import run
from tests.rest_helpers import Wire


C = '--venue coinbase '
S = C + '--product spot '
BUY = (
    S
    + 'trade place-order --symbol BTC-USD --side buy --unit quote --quantity 15 --order-type market'
)
LIMIT = (
    S
    + 'trade place-order --symbol BTC-USD --side sell --unit base --quantity 0.1 --order-type limit --price 100'
)
SYMBOL = 'BTC-USD'
TIME = '2026-01-01T00:00:01.012000Z'
SPEC = {
    'product_id': SYMBOL,
    'product_type': 'SPOT',
    'status': 'online',
    'price': '100',
    'is_disabled': False,
    'trading_disabled': False,
    'cancel_only': False,
    'post_only': False,
    'limit_only': False,
    'auction_mode': False,
    'view_only': False,
    'base_currency_id': 'BTC',
    'quote_currency_id': 'USD',
    'price_increment': '0.1',
    'base_increment': '0.001',
    'quote_increment': '0.01',
    'base_min_size': '0.001',
    'base_max_size': '20',
    'quote_min_size': '1',
    'quote_max_size': '2000',
}
OID = '11111111-1111-4111-8111-111111111111'
CID = '22222222-2222-4222-8222-222222222222'
SUCCESS = {'order_id': OID, 'client_order_id': CID, 'product_id': SYMBOL, 'side': 'BUY'}
ORDER = SUCCESS | {
    'product_type': 'SPOT',
    'status': 'OPEN',
    'filled_size': '0',
    'size_in_quote': True,
    'order_configuration': {'market_market_ioc': {'quote_size': '15'}},
}
TICK = {
    'trade_id': '11',
    'product_id': SYMBOL,
    'side': 'SELL',
    'time': TIME,
    'price': '101',
    'size': '1',
}


@pytest.fixture
def api(monkeypatch: pytest.MonkeyPatch) -> Wire:
    monkeypatch.setattr(CoinbaseSpot, 'new_id', staticmethod(lambda: CID))
    return Wire(monkeypatch, 'coinbase', 'api.coinbase.com')


@pytest.fixture
def key() -> ec.EllipticCurvePublicKey:
    private = ec.generate_private_key(ec.SECP256R1())
    pem = private.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.TraditionalOpenSSL,
        serialization.NoEncryption(),
    ).decode()
    profiles.save(
        'coinbase', lambda: ('organizations/test/apiKeys/offline', pem.replace('\n', '\\n'))
    )
    return private.public_key()


def test_product_scope(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    assert isinstance(create_exchange('coinbase', product='spot'), CoinbaseSpot)
    with pytest.raises(UnsupportedError):
        create_exchange('coinbase')
    assert run(C + 'capabilities', '') == 0
    assert json.loads(capsys.readouterr().out)['product'] == 'spot'
    assert run(C + 'status', '') == 0
    capsys.readouterr()
    assert run(C + 'trade place-order --symbol BTC-USD') == 3
    result = json.loads(capsys.readouterr().out)
    assert result['status'] == 'not_sent'
    assert result['error']['capability'] == 'product'
    assert run(C + '--product usdt_perpetual capabilities', '') == 3
    assert run(BUY.replace('side buy', 'side sell'), '') == 3
    assert not api.calls


def test_public_feeds(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    api.reply(
        {'products': [SPEC], 'pagination': {'has_next': False}},
        SPEC,
        SPEC,
        SPEC,
        {'trades': [TICK, TICK | {'trade_id': '12', 'side': 'BUY'}]},
        SPEC,
        {
            'pricebook': {
                'product_id': SYMBOL,
                'time': TIME,
                'asks': [TICK],
                'bids': [TICK | {'price': '100'}],
            }
        },
        SPEC,
        {
            'candles': [
                {
                    'start': '1700000000',
                    'open': '1',
                    'close': '2',
                    'high': '2',
                    'low': '1',
                    'volume': '3',
                }
            ]
        },
    )
    for op in (
        'get-instruments',
        'get-ticker --symbol BTC-USD',
        'get-recent-trades --symbol BTC-USD',
        'get-order-book --symbol BTC-USD',
        'get-candles --symbol BTC-USD',
    ):
        assert run(S + 'market ' + op, '') == 0
        result = json.loads(capsys.readouterr().out)
        if 'trades' in op:
            assert [i['takerSide'] for i in result['data']] == ['buy', 'sell']
        if 'candles' in op:
            assert result['data'][0]['quoteVolume'] is None
    assert all('Authorization' not in c[2] for c in api.calls)


@pytest.mark.parametrize(
    'field', ['cancel_only', 'post_only', 'trading_disabled', 'limit_only', 'auction_mode']
)
def test_product_status(api: Wire, field: str) -> None:
    api.reply(SPEC | {field: True})
    assert run(BUY, '--check') != 0
    assert len(api.calls) == 1


@pytest.mark.parametrize(
    ('policy', 'kind'),
    [
        (' --post-only', 'limit_limit_gtc'),
        (' --time-in-force fok', 'limit_limit_fok'),
        (' --time-in-force ioc', 'sor_limit_ioc'),
    ],
)
def test_limit(api: Wire, policy: str, kind: str, capsys: pytest.CaptureFixture[str]) -> None:
    assert run(LIMIT + policy, '') == 0
    cfg = json.loads(capsys.readouterr().out)['order']['order_configuration']
    assert cfg[kind]['base_size'] == '0.1'
    assert cfg[kind]['limit_price'] == '100'
    assert not api.calls


def verify(api: Wire, key: ec.EllipticCurvePublicKey) -> None:
    nonces = set()
    for method, url, h, _ in api.calls:
        if '/market/' in url:
            assert 'Authorization' not in h
            continue
        token = h['Authorization'].removeprefix('Bearer ')
        header = jwt.get_unverified_header(token)
        assert header['nonce'] not in nonces
        nonces.add(header['nonce'])
        claims = jwt.decode(token, key, algorithms=['ES256'], issuer='cdp')
        assert claims['exp'] - claims['nbf'] == 120
        assert claims['sub'] == header['kid']
        assert claims['uri'] == method + ' api.coinbase.com' + urlsplit(url).path


@pytest.mark.parametrize(
    ('reply', 'code'),
    [
        ({'success': True, 'success_response': SUCCESS}, 0),
        ({'success': True, 'success_response': SUCCESS | {'client_order_id': 'wrong'}}, 6),
        ({'success': False, 'error_response': {'error': 'INVALID_PRODUCT_ID'}}, 4),
        ({'success': False, 'error_response': {'error': 'unknown'}}, 6),
        (TimeoutError(), 6),
    ],
)
def test_receipt(
    api: Wire,
    key: ec.EllipticCurvePublicKey,
    reply: object,
    code: int,
    capsys: pytest.CaptureFixture[str],
) -> None:
    api.reply(SPEC, reply)
    assert run(BUY) == code
    out = capsys.readouterr()
    assert 'apiKeys' not in out.out + out.err
    assert 'PRIVATE KEY' not in out.out + out.err
    assert len(api.calls) == 2
    assert api.calls[-1][0] == 'POST'
    assert api.body()['order_configuration'] == {'market_market_ioc': {'quote_size': '15'}}
    if code == 6:
        api.reply(
            {'orders': [], 'cursor': 'next', 'has_next': True},
            {'orders': [ORDER], 'has_next': False},
        )
        assert run(json.loads(out.out)['lookup'].removeprefix('vt '), '') == 0
        assert api.params()['cursor'] == ['next']
        assert json.loads(capsys.readouterr().out)['data'][0]['quantityUnit'] == 'quote'
    verify(api, key)


def test_cancel(api: Wire, key: ec.EllipticCurvePublicKey) -> None:
    api.reply(SPEC, {'order': ORDER}, {'results': [{'success': True, 'order_id': OID}]})
    cmd = S + 'trade cancel-order --symbol BTC-USD --order-ids ' + OID
    assert run(cmd) == 0
    assert api.body() == {'order_ids': [OID]}
    api.reply(SPEC, {'order': ORDER | {'product_type': 'FUTURE'}})
    assert run(cmd) == 1
    assert len(api.calls) == 5
    verify(api, key)


def test_private(
    api: Wire, key: ec.EllipticCurvePublicKey, capsys: pytest.CaptureFixture[str]
) -> None:
    value = {'currency': 'BTC', 'value': '1'}
    account = {
        'currency': 'BTC',
        'available_balance': value,
        'hold': value,
        'active': True,
        'name': 'PRIVATE',
    }
    api.reply(
        {'accounts': [], 'has_next': True, 'cursor': 'opaque'},
        {'accounts': [account], 'has_next': False},
        SPEC,
        {'fee_tier': {'maker_fee_rate': '0.004', 'taker_fee_rate': '0.005'}},
        {'orders': [ORDER]},
        {'fills': [TICK | {'trade_type': 'FILL', 'order_id': OID, 'size_in_quote': False}]},
    )
    for cmd in (
        'account get-balance',
        'account get-fee-rates --symbol BTC-USD',
        'trade get-open-orders --symbol BTC-USD',
        'trade get-fills --symbol BTC-USD',
    ):
        assert run(S + cmd, '') == 0
        assert 'PRIVATE' not in capsys.readouterr().out
    verify(api, key)


def test_invalid_key(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    api.login()
    assert run(S + 'account get-balance', '') == 1
    assert not api.calls
    result = capsys.readouterr()
    assert 'fake-' not in result.out + result.err


CASH_FILL = TICK | {
    'trade_type': 'FILL',
    'order_id': OID,
    'size_in_quote': False,
    'trade_time': TIME,
    'commission': '0.02',
    'user_id': 'sensitive',
}
FILL_HISTORY = S + 'trade get-fill-history --symbol BTC-USD'


def test_fill_history(
    api: Wire,
    key: ec.EllipticCurvePublicKey,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    end = 1767225601013
    monkeypatch.setattr(records, 'time', SimpleNamespace(time_ns=lambda: end * 1_000_000))
    monkeypatch.setattr(records, 'sleep', AsyncMock())
    api.reply(
        {'fills': [CASH_FILL, CASH_FILL | {'trade_type': 'REVERSAL'}], 'cursor': 'a+/:='},
        {
            'fills': [
                CASH_FILL
                | {
                    'trade_id': '12',
                    'trade_time': '2025-12-25T00:00:01.013Z',
                    'size_in_quote': True,
                },
                CASH_FILL | {'trade_id': '13', 'trade_time': '2026-01-01T00:00:01.013Z'},
            ],
            'cursor': '',
        },
    )
    assert run(FILL_HISTORY, '') == 0
    report = json.loads(capsys.readouterr().out)
    assert report['count'] == 2
    assert report['excluded'] == 1
    assert report['quantityUnit'] is None
    assert [(i['tradeId'], i['quantityUnit'], i['tradeTimeMs']) for i in report['data']] == [
        ('11', 'base', end - 1),
        ('12', 'quote', report['startMs']),
    ]
    assert 'sensitive' not in str(report)
    assert api.params(0)['start_sequence_timestamp'] == ['2025-12-25T00:00:01.012Z']
    assert api.params(1)['cursor'] == ['a+/:=']
    verify(api, key)


@pytest.mark.parametrize(
    'update',
    [
        {'size_in_quote': 'false'},
        {'product_id': 'ETH-USD'},
        {'product_type': 'FUTURE'},
        {'trade_time': None},
        {},
    ],
)
def test_incomplete_fill_history(
    api: Wire,
    key: ec.EllipticCurvePublicKey,
    monkeypatch: pytest.MonkeyPatch,
    update: dict[str, object],
) -> None:
    end = 1767225601013
    monkeypatch.setattr(records, 'time', SimpleNamespace(time_ns=lambda: end * 1_000_000))
    monkeypatch.setattr(records, 'sleep', AsyncMock())
    api.reply(
        {'fills': [CASH_FILL | update], 'cursor': 'repeat'}, {'fills': [], 'cursor': 'repeat'}
    )
    assert run(FILL_HISTORY + ' --export-dir .', '') == 1
    assert len(api.calls) == (1 if update else 2)
    assert not list(Path().glob('*.json'))
    verify(api, key)


CASH_HISTORY = S + 'trade get-order-history --symbol BTC-USD'


def test_cash_order_history(
    api: Wire,
    key: ec.EllipticCurvePublicKey,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    end = 1767225601013
    monkeypatch.setattr(records, 'time', SimpleNamespace(time_ns=lambda: end * 1_000_000))
    monkeypatch.setattr(records, 'sleep', AsyncMock())
    data = ORDER | {'created_time': TIME, 'filled_size': '0.1', 'private': 'sensitive'}
    api.reply(
        {'orders': [data], 'has_next': True, 'cursor': 'a+/='},
        {
            'orders': [
                data
                | {
                    'order_id': CID,
                    'created_time': '2025-12-25T00:00:01.013Z',
                    'status': 'CANCEL_QUEUED',
                }
            ],
            'has_next': False,
        },
    )
    assert run(CASH_HISTORY, '') == 0
    report = json.loads(capsys.readouterr().out)
    assert report['count'] == 2
    assert report['scope'] == 'RETAIL_ADVANCED'
    assert 'sensitive' not in str(report)
    item, pending = report['data']
    assert item['state'] == 'partially_filled'
    assert item['quantityUnit'] == 'quote'
    assert pending['state'] == 'cancel_pending'
    assert pending['createdMs'] == report['startMs']
    assert api.params(0)['product_ids'] == [SYMBOL]
    assert api.params(0)['order_placement_source'] == ['RETAIL_ADVANCED']
    assert api.params(1)['cursor'] == ['a+/=']
    assert api.params(1)['start_date'] == ['2025-12-25T00:00:01.013Z']
    assert api.params(1)['end_date'] == ['2026-01-01T00:00:01.013Z']
    verify(api, key)


@pytest.mark.parametrize(
    'update',
    [
        {'size_in_quote': 1},
        {'product_type': 'FUTURE'},
        {'created_time': '2026-01-01T00:00:01.013Z'},
        {'order_placement_source': 'RETAIL_SIMPLE'},
        {},
    ],
)
def test_bad_cash_order_history(
    api: Wire,
    key: ec.EllipticCurvePublicKey,
    monkeypatch: pytest.MonkeyPatch,
    update: dict[str, object],
) -> None:
    end = 1767225601013
    monkeypatch.setattr(records, 'time', SimpleNamespace(time_ns=lambda: end * 1_000_000))
    monkeypatch.setattr(records, 'sleep', AsyncMock())
    page = {
        'orders': [ORDER | {'created_time': TIME} | update],
        'has_next': True,
        'cursor': 'repeat',
    }
    api.reply(page, page)
    assert run(CASH_HISTORY + ' --export-dir .', '') == 1
    assert len(api.calls) == (1 if update else 2)
    assert not list(Path().glob('*.json'))
    verify(api, key)


EDIT = S + 'trade amend-order --symbol BTC-USD --order-id ' + OID
CB_LIMIT = ORDER | {
    'size_in_quote': False,
    'order_configuration': {
        'limit_limit_gtc': {'limit_price': '100', 'base_size': '0.3', 'post_only': True}
    },
}


@pytest.mark.parametrize(
    ('reply', 'code'),
    [
        ({'success': True, 'errors': []}, 0),
        ({'success': True, 'order_id': CID}, 6),
        ({'success': False, 'errors': [{'edit_failure_reason': 'failed'}]}, 4),
        ({'success': True, 'errors': [{}]}, 6),
        (TimeoutError(), 6),
    ],
)
def test_edit(
    api: Wire,
    key: ec.EllipticCurvePublicKey,
    reply: object,
    code: int,
    capsys: pytest.CaptureFixture[str],
) -> None:
    api.reply(SPEC, {'order': CB_LIMIT}, reply)
    assert run(EDIT + ' --price 101 --unit base --quantity 0.4') == code
    assert json.loads(capsys.readouterr().out)['lookup'].endswith('--order-id ' + OID)
    assert api.body() == {'order_id': OID, 'price': '101', 'size': '0.4'}
    assert len(api.calls) == 3
    assert api.calls[-1][1].endswith('/orders/edit')
    verify(api, key)


def test_edit_scope(api: Wire, key: ec.EllipticCurvePublicKey) -> None:
    assert run(EDIT + ' --price 100') == 3
    assert not api.calls
    api.reply(SPEC, {'order': CB_LIMIT | {'attached_order_id': 'attached'}})
    assert run(EDIT + ' --price 101 --unit base --quantity 0.4') == 1
    assert len(api.calls) == 2
    verify(api, key)


@pytest.mark.parametrize('case', ['ok', 'missing', 'duplicate', 'unknown', 'timeout', 'wrong'])
def test_bulk_cancel(
    api: Wire, key: ec.EllipticCurvePublicKey, case: str, capsys: pytest.CaptureFixture[str]
) -> None:
    second = '33333333-3333-4333-8333-333333333333'
    a = {'success': True, 'order_id': OID}
    b = {
        'success': case != 'unknown',
        'order_id': second,
        'product_id': 'ETH-USD' if case == 'wrong' else SYMBOL,
    }
    raw = {'results': [a] if case == 'missing' else [a if case == 'duplicate' else b, a]}
    api.reply(
        SPEC,
        {'order': ORDER},
        {'order': ORDER | {'order_id': second}},
        TimeoutError() if case == 'timeout' else raw,
    )
    assert run(S + f'trade cancel-order --symbol BTC-USD --order-ids {OID} {second}') == (
        0 if case == 'ok' else 6
    )
    result = json.loads(capsys.readouterr().out)
    assert [item['ordId'] for item in result['results']] == [OID, second]
    assert api.body() == {'order_ids': [OID, second]}
    assert [m for m, *_ in api.calls] == ['GET', 'GET', 'GET', 'POST']
    verify(api, key)


@pytest.mark.parametrize('cmd', [BUY, LIMIT.replace('sell', 'buy')])
@pytest.mark.parametrize('case', ['accepted', 'timeout'])
def test_spot_bracket(
    api: Wire,
    key: ec.EllipticCurvePublicKey,
    cmd: str,
    case: str,
    capsys: pytest.CaptureFixture[str],
) -> None:
    blocked = case == 'timeout'
    api.reply(
        *([SPEC, SPEC] if cmd == BUY else [SPEC]),
        TimeoutError() if blocked else {'success': True, 'success_response': SUCCESS},
    )
    assert run(cmd + ' --bracket 110 90') == (6 if blocked else 0)
    data = json.loads(capsys.readouterr().out)
    assert data['events'][0]['protection'] == 'bracket'
    assert data['protectionVerified'] is False
    assert 'repricing' in data['events'][0]['warning']
    assert sum(c[0] == 'POST' for c in api.calls) == 1
    assert api.body()['attached_order_configuration'] == {
        'trigger_bracket_gtc': {'limit_price': '110', 'stop_trigger_price': '90'}
    }
    verify(api, key)


def test_invalid_bracket(api: Wire) -> None:
    for cmd in (
        LIMIT,
        LIMIT.replace('sell', 'buy') + ' --post-only',
        LIMIT.replace('sell', 'buy') + ' --time-in-force ioc',
    ):
        assert run(cmd + ' --bracket 110 90') == 3
    for args in ('90 110', '110 100', '110', '110 90 --sl 80', '110 90 --tp-type last'):
        with pytest.raises(SystemExit):
            run(LIMIT.replace('sell', 'buy') + ' --bracket ' + args)
    assert (
        run(BUY.replace('coinbase', 'okx').replace('BTC-USD', 'BTC-USDT') + ' --bracket 110 90')
        == 3
    )
    assert run(BUY + ' --tp 110 --sl 90') == 3
    assert not api.calls
    api.reply(SPEC, SPEC, SPEC)
    assert run(BUY + ' --bracket 105.01 90') == 1
    assert run(BUY + ' --bracket 99 89') == 1
    assert len(api.calls) == 3


def test_bracket_details(
    api: Wire, key: ec.EllipticCurvePublicKey, capsys: pytest.CaptureFixture[str]
) -> None:
    report = ORDER | {
        'attached_order_id': CID,
        'attached_order_configuration': {
            'trigger_bracket_gtc': {
                'limit_price': '110',
                'stop_trigger_price': '90',
                'private': 'sensitive',
            }
        },
    }
    api.reply({'order': report})
    assert run(S + 'trade get-order --symbol BTC-USD --order-id ' + OID, '') == 0
    item = json.loads(capsys.readouterr().out)['data'][0]
    assert item['hasAttached'] is True
    assert item['attached_order_id'] == CID
    assert item['bracket'] == {'limit_price': '110', 'stop_trigger_price': '90'}
    verify(api, key)


EXIT = S + 'trade place-algo-order --symbol BTC-USD --unit base --quantity 0.1 --side '


@pytest.mark.parametrize(
    ('args', 'level', 'direction'),
    [
        ('sell --tp 110 --tp-limit 111', '110', 'UP'),
        ('sell --sl 90 --sl-limit 89', '90', 'DOWN'),
        ('buy --tp 90 --tp-limit 89', '90', 'DOWN'),
        ('buy --sl 110 --sl-limit 111', '110', 'UP'),
        ('sell --bracket 110 90', '110', ''),
    ],
)
def test_standalone_spot_exit(
    api: Wire,
    key: ec.EllipticCurvePublicKey,
    args: str,
    level: str,
    direction: str,
    capsys: pytest.CaptureFixture[str],
) -> None:
    side = args.split(maxsplit=1)[0].upper()
    api.reply(SPEC, SPEC, {'success': True, 'success_response': SUCCESS | {'side': side}})
    assert run(EXIT + args) == 0
    result = json.loads(capsys.readouterr().out)
    assert result['events'][0]['protection'] == 'standalone'
    assert result['protectionVerified'] is False
    assert len(api.calls) == 3
    payload = api.body()
    assert 'attached_order_configuration' not in payload
    assert payload['side'] == side
    config = payload['order_configuration']
    if direction:
        assert config == {
            'stop_limit_stop_limit_gtc': {
                'base_size': '0.1',
                'limit_price': args.rsplit(maxsplit=1)[-1],
                'stop_price': level,
                'stop_direction': 'STOP_DIRECTION_STOP_' + direction,
            }
        }
    else:
        assert config == {
            'trigger_bracket_gtc': {
                'base_size': '0.1',
                'limit_price': '110',
                'stop_trigger_price': '90',
            }
        }
        assert 'repricing' in result['events'][0]['warning']
    verify(api, key)


def test_stop_limits_require_prices(api: Wire) -> None:
    assert run(EXIT + 'buy --bracket 90 110') == 3
    assert run(EXIT + 'sell --tp 110 --tp-limit 110 --sl 90 --sl-limit 90') == 3
    assert run(EXIT + 'sell --sl 90') == 3
    with pytest.raises(SystemExit):
        run(EXIT + 'sell --bracket 110 90 --sl 90')
    assert not api.calls
    api.reply(SPEC, SPEC, SPEC)
    assert run(EXIT + 'sell --bracket 110.01 90') == 1
    assert run(EXIT + 'sell --bracket 97 90') == 1
    assert len(api.calls) == 3


def test_cash_client_reference(
    api: Wire, key: ec.EllipticCurvePublicKey, capsys: pytest.CaptureFixture[str]
) -> None:
    ref = 'ref-01'
    api.reply(
        SPEC, TimeoutError(), {'orders': [ORDER | {'client_order_id': ref}], 'has_next': False}
    )
    assert run(BUY + ' --client-id ' + ref) == 6
    result = json.loads(capsys.readouterr().out)
    assert result['clOrdId'] == ref
    assert 'existing' in result['events'][0]['clientIdNotice']
    assert api.body()['client_order_id'] == ref
    assert run(result['lookup'].removeprefix('vt '), '') == 0
    assert json.loads(capsys.readouterr().out)['data'][0]['clOrdId'] == ref
    assert len(api.calls) == 3
    verify(api, key)


@pytest.mark.usefixtures('key')
@pytest.mark.parametrize(
    ('cmd', 'key_name', 'collection', 'fraction'),
    [
        (FILL_HISTORY, 'start_sequence_timestamp', 'fills', '011'),
        (CASH_HISTORY, 'start_date', 'orders', '012'),
    ],
)
def test_explicit_history_dates(
    api: Wire, cmd: str, key_name: str, collection: str, fraction: str
) -> None:
    api.reply({collection: [], 'has_next': False})
    assert run(cmd + ' --start-time 1767225601012 --end-time 1767225601013', '') == 0
    assert api.params()[key_name] == [f'2026-01-01T00:00:01.{fraction}Z']
    assert api.params()[key_name.replace('start', 'end')] == ['2026-01-01T00:00:01.013Z']


def test_single_opening(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    start = 1704067200000
    cmd = S + 'market get-candles --symbol BTC-USD --limit 1'
    api.reply(
        SPEC,
        {
            'candles': [
                {
                    'start': str(start // 1000),
                    'open': '1',
                    'close': '2',
                    'high': '2',
                    'low': '1',
                    'volume': '1',
                }
            ]
        },
    )
    assert run(cmd + f' --start-time {start} --end-time {start + 1}', '') == 0
    assert api.params()['start'] == ['1704067200']
    assert api.params()['end'] == ['1704070799']
    result = json.loads(capsys.readouterr().out)
    assert result['count'] == 1
    assert not result['remainingWindows']
    api.reply(SPEC)
    assert run(cmd + f' --start-time {start + 1} --end-time {start + 3600000}', '') == 0
    assert json.loads(capsys.readouterr().out)['data'] == []
    assert len(api.calls) == 3


@pytest.mark.parametrize(
    ('trade', 'expected'), [(True, True), (False, False), (None, None), ('true', None)]
)
def test_portfolio_key_permissions(
    api: Wire,
    key: ec.EllipticCurvePublicKey,
    capsys: pytest.CaptureFixture[str],
    trade: object,
    expected: object,
) -> None:
    api.reply(
        {
            'can_view': True,
            'can_trade': trade,
            'can_transfer': False,
            'portfolio_uuid': 'private-portfolio',
            'portfolio_type': 'private-type',
        }
    )
    assert run(S + 'account get-permissions', '') == 0
    streams = capsys.readouterr()
    assert 'private-' not in streams.out + streams.err
    result = json.loads(streams.out)
    expected_flags = {
        'authenticated': True,
        'scope': 'api_key',
        'tradeScope': 'portfolio',
        'productEligibilityVerified': False,
        'canTrade': expected,
        'canRead': True,
        'canTransfer': False,
    }
    assert expected_flags.items() <= result.items()
    assert 'canCancel' not in result
    assert len(api.calls) == 1
    verify(api, key)
    assert api.calls[0][:2] == ('GET', 'https://api.coinbase.com/api/v3/brokerage/key_permissions')


PREVIEW = {
    'order_total': '15.00',
    'commission_total': '0.02',
    'base_size': '0.15',
    'quote_size': '15.00',
    'is_max': False,
    'best_bid': '99.90',
    'best_ask': '100.10',
    'errs': [],
    'warning': ['SMALL_ORDER', 'PRIVATE_DESCRIPTION'],
    'preview_id': 'sensitive',
    'retail_portfolio_id': 'sensitive',
}


def test_signed_order_preview(
    api: Wire, key: ec.EllipticCurvePublicKey, capsys: pytest.CaptureFixture[str]
) -> None:
    api.reply(SPEC, SPEC, PREVIEW)
    assert run(BUY + ' --bracket 110 90', '--precheck') == 0
    report = json.loads(capsys.readouterr().out)
    assert report['submitted'] is False
    assert report['precheckKind'] == 'order_preview'
    assert report['protectionVerified'] is False
    assert report['quantityUnit'] == 'quote'
    assert report['estimate']['commission_total'] == '0.02'
    assert report['warnings'] == ['SMALL_ORDER', 'UNKNOWN']
    assert 'sensitive' not in str(report)
    assert 'PRIVATE_DESCRIPTION' not in str(report)
    assert api.calls[-1][1] == 'https://api.coinbase.com/api/v3/brokerage/orders/preview'
    assert (
        report['order']
        == api.body()
        == {
            'product_id': SYMBOL,
            'side': 'BUY',
            'order_configuration': {'market_market_ioc': {'quote_size': '15'}},
            'attached_order_configuration': {
                'trigger_bracket_gtc': {'limit_price': '110', 'stop_trigger_price': '90'}
            },
        }
    )
    verify(api, key)


def test_limit_preview(
    api: Wire, key: ec.EllipticCurvePublicKey, capsys: pytest.CaptureFixture[str]
) -> None:
    async def invoke() -> None:
        async with CoinbaseSpot() as ex:
            result = await ex.trade.place_order(
                symbol=SYMBOL,
                side='sell',
                unit='base',
                quantity='0.15',
                order_type='limit',
                price='100',
                post_only=True,
                precheck=True,
            )
            estimate = result.final['estimate']
            assert isinstance(estimate, dict)
            assert estimate['base_size'] == '0.15'

    assert run(LIMIT + ' --client-id ' + CID, '--precheck') == 3
    assert not api.calls
    capsys.readouterr()
    api.reply(SPEC, PREVIEW)
    with pytest.MonkeyPatch.context() as patch:
        for stream in (sys.stdout, sys.stderr):
            patch.setattr(stream, 'isatty', lambda: True)
        asyncio.run(invoke())
    assert api.body()['order_configuration'] == {
        'limit_limit_gtc': {'base_size': '0.15', 'limit_price': '100', 'post_only': True}
    }
    verify(api, key)


@pytest.mark.parametrize(
    'reply',
    [
        PREVIEW | {'errs': ['private']},
        PREVIEW | {'warning': {}},
        PREVIEW | {'product_id': 'BTC-USDT'},
        PREVIEW | {'order_id': OID},
        PREVIEW | {'success': False},
        PREVIEW | {'order_total': '0'},
        PREVIEW | {'quote_size': '12'},
        PREVIEW | {'commission_total': 'NaN'},
        {'success': True, 'success_response': SUCCESS},
        TimeoutError(),
    ],
)
def test_preview_failure(
    api: Wire, key: ec.EllipticCurvePublicKey, capsys: pytest.CaptureFixture[str], reply: object
) -> None:
    api.reply(SPEC, reply)
    assert run(BUY, '--precheck') == 1
    out = capsys.readouterr().out
    assert 'prechecked' not in out
    assert 'private' not in out
    assert len(api.calls) == 2
    assert api.calls[-1][1].endswith('/orders/preview')
    verify(api, key)


PREVIEW_EDIT = EDIT + ' --price 101 --quantity 0.4 --unit base'
EDIT_COSTS = {
    'errors': [],
    'base_size': '0.40',
    'quote_size': '40.4',
    'order_total': '40.4',
    'commission_total': '0.01',
    'average_filled_price': '100',
}


def test_edit_preview(
    api: Wire, key: ec.EllipticCurvePublicKey, capsys: pytest.CaptureFixture[str]
) -> None:
    api.reply(
        SPEC, {'order': CB_LIMIT | {'filled_size': '0.2'}}, EDIT_COSTS | {'private': 'sensitive'}
    )
    assert run(PREVIEW_EDIT, '--precheck') == 0
    result = json.loads(capsys.readouterr().out)
    assert result['status'] == 'prechecked'
    assert result['submitted'] is False
    assert result['precheckKind'] == 'edit_preview'
    assert result['ordId'] == OID
    assert result['estimate']['average_filled_price'] == '100'
    assert result['current']['accFillSz'] == '0.2'
    assert result['current']['state'] == 'partially_filled'
    assert result['change'] == api.body() == {'order_id': OID, 'price': '101', 'size': '0.4'}
    assert 'sensitive' not in str(result)
    assert CID not in str(result)
    assert [a[0] for a in api.calls] == ['GET', 'GET', 'POST']
    assert api.calls[-1][1].endswith('/orders/edit_preview')
    verify(api, key)


@pytest.mark.parametrize(
    'failure',
    [
        {'errors': [{'preview_failure_reason': 'private'}]},
        PREVIEW,
        EDIT_COSTS | {'order_id': CID},
        EDIT_COSTS | {'success': True},
        EDIT_COSTS | {'base_size': '0.3'},
        TimeoutError(),
    ],
)
def test_edit_preview_mismatch(
    api: Wire, key: ec.EllipticCurvePublicKey, capsys: pytest.CaptureFixture[str], failure: object
) -> None:
    api.reply(SPEC, {'order': CB_LIMIT}, failure)
    assert run(PREVIEW_EDIT, '--precheck') == 1
    assert 'private' not in capsys.readouterr().out
    assert len(api.calls) == 3
    assert api.calls[-1][1].endswith('/edit_preview')
    verify(api, key)


def test_edit_precheck_gates(
    api: Wire, key: ec.EllipticCurvePublicKey, capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit):
        run(PREVIEW_EDIT, '--precheck --submit')
    assert (
        run(
            PREVIEW_EDIT.replace('coinbase', 'okx')
            .replace('BTC-USD', 'BTC-USDT')
            .replace(OID, '123'),
            '--precheck',
        )
        == 3
    )
    assert 'amend_precheck' in capsys.readouterr().out
    assert not api.calls
    api.reply(SPEC, {'order': CB_LIMIT | {'filled_size': '0.2'}})
    assert run(PREVIEW_EDIT.replace('0.4', '0.2'), '--precheck') == 1
    api.reply(SPEC, {'order': CB_LIMIT | {'attached_order_id': CID}})
    assert run(PREVIEW_EDIT, '--precheck') == 1
    assert all(call[0] == 'GET' for call in api.calls)
    verify(api, key)
