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


PREFIX = '--venue bybit '
SYMBOL = 'BTCUSDT'
PRODUCT: Row = {
    'symbol': SYMBOL,
    'contractType': 'LinearPerpetual',
    'status': 'Trading',
    'baseCoin': 'BTC',
    'quoteCoin': 'USDT',
    'settleCoin': 'USDT',
    'deliveryTime': '0',
    'isPreListing': False,
    'unifiedMarginTrade': True,
    'priceFilter': {'tickSize': '0.1'},
    'lotSizeFilter': {
        'minOrderQty': '0.001',
        'maxOrderQty': '100',
        'qtyStep': '0.001',
        'maxMktOrderQty': '50',
        'minNotionalValue': '5',
    },
}
TICKER: Row = {'symbol': SYMBOL, 'lastPrice': '100000', 'markPrice': '100001'}
ORDER: Row = {
    'orderId': 'abc-123',
    'symbol': SYMBOL,
    'orderStatus': 'New',
    'orderLinkId': 'customer',
    'stopOrderType': 'UNKNOWN',
}
KEY: Row = {'readOnly': 0, 'permissions': {'ContractTrade': ['Order']}, 'apiKey': 'sensitive'}


def reply(result: Row) -> Row:
    return {'retCode': 0, 'result': result}


def page(*items: Row, cursor: str = '') -> Row:
    return reply({'category': 'linear', 'list': items, 'nextPageCursor': cursor})


@pytest.fixture
def api(monkeypatch: pytest.MonkeyPatch) -> Wire:
    return Wire(monkeypatch, 'bybit', 'api.bybit.com')


def test_public(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    api.reply(page(PRODUCT), page(PRODUCT), page(TICKER))
    assert run(PREFIX + 'market get-instrument --symbol BTCUSDT', '') == 0
    meta = json.loads(capsys.readouterr().out)
    assert meta['price_tick'] == '0.1'
    assert meta['quantity_unit'] == 'base'
    assert run(PREFIX + 'market get-ticker --symbol BTCUSDT', '') == 0
    assert all('X-BAPI-API-KEY' not in c[2] for c in api.calls)
    assert api.params() == {'category': ['linear'], 'symbol': [SYMBOL]}


@pytest.mark.parametrize(
    'bad',
    [
        {'symbol': 'BTCUSDC'},
        {'contractType': 'LinearFutures'},
        {'status': 'PreLaunch'},
        {'deliveryTime': '123'},
    ],
)
def test_wrong_product(api: Wire, bad: Row) -> None:
    api.reply(page(PRODUCT | bad))
    assert run(PREFIX + 'market get-instrument --symbol BTCUSDT', '') != 0


def test_private_key_and_signature(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    api.login()
    api.reply(reply(KEY), page(ORDER))
    assert run(PREFIX + 'account get-permissions', '') == 0
    out = capsys.readouterr().out
    assert 'sensitive' not in out
    assert json.loads(out)['canTrade']
    assert run(PREFIX + 'trade get-order --symbol BTCUSDT --order-id abc-123', '') == 0
    _, url, headers, _ = api.calls[-1]
    assert headers['X-BAPI-API-KEY'] == 'fake-key'
    message = headers['X-BAPI-TIMESTAMP'] + 'fake-key5000' + urlsplit(url).query
    assert headers['X-BAPI-SIGN'] == hmac.digest(b'fake-secret', message.encode(), 'sha256').hex()
    assert api.params()['orderId'] == ['abc-123']


@pytest.mark.parametrize(
    ('cmd', 'route', 'record'),
    [
        ('account get-positions', 'position/list', {'size': '1'}),
        ('trade get-open-orders', 'order/realtime', ORDER),
        ('trade get-open-algo-orders', 'order/realtime', {'stopOrderType': 'Stop'}),
        (
            'trade get-algo-order --algo-client-id customer',
            'order/realtime',
            ORDER | {'stopOrderType': 'Stop'},
        ),
        ('trade get-fills', 'execution/list', {'execId': '2'}),
        ('trade get-fill-history', 'execution/list', {'execId': '1'}),
        ('account get-position-history', 'position/closed-pnl', {'closedPnl': '2'}),
        (
            'account get-bills',
            'account/transaction-log',
            {'currency': 'USDT', 'category': 'linear', 'type': 'TRADE'},
        ),
    ],
)
def test_private_routes(
    api: Wire, cmd: str, route: str, record: Row, capsys: pytest.CaptureFixture[str]
) -> None:
    api.login()
    api.reply(page(record | {'symbol': SYMBOL, 'secret': 'do-not-print'}))
    assert run(PREFIX + cmd + ' --symbol BTCUSDT', '') == 0
    assert urlsplit(api.calls[-1][1]).path == '/v5/' + route
    out = capsys.readouterr().out
    assert 'do-not-print' not in out
    assert json.loads(out)['data'][0]['symbol'] == SYMBOL


def test_balance(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    api.login()
    api.reply(
        page(
            {
                'accountType': 'UNIFIED',
                'coin': [{'coin': 'USDT', 'equity': '123'}, {'coin': 'USDC'}],
            }
        )
    )
    assert run(PREFIX + 'account get-balance', '') == 0
    assert json.loads(capsys.readouterr().out)['data'] == [{'coin': 'USDT', 'equity': '123'}]


def test_cursor_and_filter(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    api.login()
    api.reply(
        page({'symbol': 'OTHER'}, cursor='a%3Ab'),
        page({'symbol': SYMBOL, 'currency': 'USDT', 'category': 'linear'}),
    )
    assert run(PREFIX + 'account get-bills --symbol BTCUSDT', '') == 0
    assert api.params()['cursor'] == ['a:b']
    assert 'symbol' not in api.params()
    assert len(json.loads(capsys.readouterr().out)['data']) == 1
    api.reply(page(cursor='abc'), page(cursor='abc'))
    assert run(PREFIX + 'trade get-fill-history --symbol BTCUSDT', '') != 0


def test_missing_key_and_bad_responses(api: Wire) -> None:
    assert run(PREFIX + 'account get-balance', '') == 1
    assert not api.calls
    api.login()
    for reply_data in (
        transport.Response(200, b'{"retCode":0,"retCode":1}'),
        transport.Response(200, b'{"retCode":NaN}'),
        {'retCode': 1},
        page(ORDER | {'symbol': 'ETHUSDT'}),
        page(ORDER | {'orderId': 'def'}),
    ):
        api.reply(reply_data)
        assert run(PREFIX + 'trade get-order --symbol BTCUSDT --order-id abc-123', '') != 0
