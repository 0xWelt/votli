import hashlib
import hmac
import json
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

import pytest

from votli import transport

from tests.helpers import run
from tests.rest_helpers import Wire


if TYPE_CHECKING:
    from votli.cex.common import Row

PREFIX = '--venue gate '
SYMBOL = 'ETH_USDT'
SUFFIX = ' --symbol ' + SYMBOL
ROUTE = '/api/v4/futures/usdt/'
PRODUCT: Row = {
    'name': SYMBOL,
    'type': 'direct',
    'status': 'trading',
    'in_delisting': False,
    'enable_decimal': True,
    'order_size_min': '0.1',
    'order_size_max': '10000',
    'market_order_size_max': '800',
    'order_price_round': '0.01',
    'quanto_multiplier': '0.01',
}
TICKER: Row = {'contract': SYMBOL, 'last': '2000', 'mark_price': '2001'}
ACCOUNT: Row = {
    'position_mode': 'dual',
    'in_dual_mode': True,
    'currency': 'USDT',
    'user': 'sensitive',
    'total': '5',
}
POS: Row = {
    'contract': SYMBOL,
    'mode': 'dual_short',
    'pos_margin_mode': 'cross',
    'size': '-5.2',
    'leverage': '0',
}
ORDER: Row = {
    'contract': SYMBOL,
    'text': 't-client.1',
    'id': 123,
    'size': '-1.5',
    'left': '-1.5',
    'status': 'open',
    'price': '2010',
    'is_reduce_only': False,
}
PLAN: Row = {
    'initial': {
        'contract': SYMBOL,
        'amount': '1.2',
        'price': '0',
        'tif': 'ioc',
        'reduce_only': True,
    },
    'trigger': {'price': '2100', 'rule': 1, 'price_type': 0, 'strategy_type': 0},
    'id': 123,
    'id_string': '123',
    'status': 'open',
}


@pytest.fixture
def api(monkeypatch: pytest.MonkeyPatch) -> Wire:
    return Wire(monkeypatch, 'gate', 'api.gateio.ws')


def verify_signature(call: tuple[str, str, dict[str, str], bytes]) -> None:
    method, url, headers, body = call
    parts = urlsplit(url)
    assert headers['KEY'] == 'fake-key'
    assert headers['X-Gate-Size-Decimal'] == '1'
    assert len(headers['Timestamp']) == 10
    data = '\n'.join(
        [method, parts.path, parts.query, hashlib.sha512(body).hexdigest(), headers['Timestamp']]
    )
    assert headers['SIGN'] == hmac.new(b'fake-secret', data.encode(), hashlib.sha512).hexdigest()


@pytest.mark.parametrize(
    ('fractional', 'minimum', 'market_max', 'expected'),
    [(True, '0.1', '800', '800'), (False, '1', '0', '10000')],
)
def test_public(
    api: Wire,
    capsys: pytest.CaptureFixture[str],
    *,
    fractional: bool,
    minimum: str,
    market_max: str,
    expected: str,
) -> None:
    contract = PRODUCT | {
        'order_size_min': minimum,
        'enable_decimal': fractional,
        'market_order_size_max': market_max,
    }
    api.reply(contract, contract, [TICKER])
    assert run(PREFIX + 'market get-instrument' + SUFFIX, '') == 0
    data = json.loads(capsys.readouterr().out)
    assert data['quantity_unit'] == 'contract'
    assert data['minimum'] == data['step'] == minimum
    assert data['contract_size'] == '0.01'
    assert data['market_max'] == expected
    assert run(PREFIX + 'market get-ticker' + SUFFIX, '') == 0
    assert api.params() == {'contract': [SYMBOL]}
    assert all(
        c[2] == {'X-Gate-Size-Decimal': '1', 'Accept': 'application/json'} for c in api.calls
    )


@pytest.mark.parametrize(
    'change',
    [
        {'name': 'BTC_USDT'},
        {'type': 'inverse'},
        {'enable_decimal': False},
        {'in_delisting': True},
        {'status': 'prelaunch'},
    ],
)
def test_wrong_spec(api: Wire, change: Row) -> None:
    api.reply(PRODUCT | change)
    assert run(PREFIX + 'market get-instrument' + SUFFIX, '') != 0


def test_futures_permission_is_not_trade_authority(
    api: Wire, capsys: pytest.CaptureFixture[str]
) -> None:
    assert run(PREFIX + 'account get-permissions', '') == 1
    assert not api.calls
    capsys.readouterr()
    api.login()
    api.reply(
        ACCOUNT, ACCOUNT, transport.Response(401, b'{"label":"INVALID_KEY","message":"sensitive"}')
    )
    assert run(PREFIX + 'account get-permissions', '') == 0
    data = json.loads(capsys.readouterr().out)
    assert data['authenticated'] is True
    assert data['canTrade'] is None
    assert data['perm'] == 'unknown'
    assert 'total' not in data
    assert 'user' not in data
    assert run(PREFIX + 'account get-balance', '') == 0
    assert run(PREFIX + 'account get-balance', '') == 1
    assert 'sensitive' not in capsys.readouterr().out
    for call in api.calls:
        verify_signature(call)


@pytest.mark.parametrize(
    ('cmd', 'path', 'reply'),
    [
        ('account get-positions', 'dual_comp/positions/' + SYMBOL, [POS]),
        ('account get-position-history', 'position_close', [POS]),
        ('account get-bills', 'account_book', [POS]),
        ('trade get-order --client-id t-client.1', 'orders/t-client.1', ORDER),
        ('trade get-order --order-id 123', 'orders/123', ORDER),
        ('trade get-algo-order --algo-id 123', 'price_orders/123', PLAN),
        ('trade get-open-orders --ordinary-only', 'orders', [ORDER]),
        ('trade get-open-algo-orders', 'price_orders', [PLAN]),
        ('trade get-fills', 'my_trades', [ORDER]),
        ('trade get-fill-history', 'my_trades_timerange', [ORDER]),
    ],
)
def test_scoped_reads(
    api: Wire, capsys: pytest.CaptureFixture[str], cmd: str, path: str, reply: object
) -> None:
    api.login()
    api.reply(reply)
    assert run(PREFIX + cmd + SUFFIX, '') == 0
    assert urlsplit(api.calls[-1][1]).path == ROUTE + path
    verify_signature(api.calls[-1])
    data = json.loads(capsys.readouterr().out)
    assert data['quantityUnit'] == 'contract'
    assert len(data['data']) == 1


def test_pending_and_ids(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    api.login()
    oid = 9007199254740993
    api.reply(
        [ORDER | {'id': oid}],
        [PLAN],
        PLAN | {'id_string': '321'},
        PLAN | {'initial': {'contract': 'BAD_USDT'}},
        ORDER | {'id': 124},
    )
    assert run(PREFIX + 'trade get-open-orders --limit 1' + SUFFIX, '') == 0
    data = json.loads(capsys.readouterr().out)
    assert data['possiblyTruncated']
    assert [i['id'] for i in data['data']] == [str(oid), '123']
    assert run(PREFIX + 'trade get-algo-order --algo-id 123' + SUFFIX, '') == 1
    assert run(PREFIX + 'trade get-algo-order --algo-id 123' + SUFFIX, '') == 1
    assert run(PREFIX + 'trade get-order --order-id 123' + SUFFIX, '') == 1
    assert run(PREFIX + 'trade get-algo-order --algo-client-id t-1' + SUFFIX, '') == 3


def test_invalid_references(api: Wire) -> None:
    for ref in ('t-12/h', 'client', 't-' + 'a' * 29):
        with pytest.raises(SystemExit) as exc:
            run(PREFIX + 'trade get-order --client-id ' + ref + SUFFIX, '')
        assert exc.value.code == 2
    assert not api.calls


def test_paginated_history(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    api.login()
    page = [ORDER | {'id': str(i)} for i in range(100)]
    api.reply(page, [ORDER], page, page)
    assert run(PREFIX + 'trade get-fill-history' + SUFFIX, '') == 0
    assert len(json.loads(capsys.readouterr().out)['data']) == 101
    assert api.params(1) == api.params(0) | {'offset': ['100']}
    assert run(PREFIX + 'account get-bills' + SUFFIX, '') == 1
