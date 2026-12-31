import base64
import hmac
import json
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

import pytest

from tests.helpers import run
from tests.rest_helpers import Wire


if TYPE_CHECKING:
    from votli.cex.common import Row


PREFIX = '--venue bitget '
SYMBOL = 'BTCUSDT'
PRODUCT: Row = {
    'symbol': SYMBOL,
    'baseCoin': 'BTC',
    'quoteCoin': 'USDT',
    'supportMarginCoins': ['USDT'],
    'symbolType': 'perpetual',
    'symbolStatus': 'normal',
    'offTime': '-1',
    'minTradeNum': '0.0001',
    'priceEndStep': '5',
    'pricePlace': '2',
    'sizeMultiplier': '0.0001',
    'minTradeUSDT': '5',
    'maxMarketOrderQty': '10',
    'maxOrderQty': '100',
}
TICKER: Row = {'symbol': SYMBOL, 'lastPr': '100000', 'markPrice': '100001'}
ORDER: Row = {
    'symbol': SYMBOL,
    'orderId': '123',
    'clientOid': 'customer',
    'state': 'live',
    'posMode': 'hedge_mode',
    'marginMode': 'crossed',
    'marginCoin': 'USDT',
    'tradeSide': 'open',
    'orderType': 'limit',
    'side': 'sell',
}
PLAN: Row = ORDER | {
    'planStatus': 'not_trigger',
    'planType': 'profit_plan',
    'posSide': 'short',
    'executePrice': '0',
}
KEY: Row = {'authorities': ['coow', 'cpor'], 'userId': 'sensitive'}


def reply(data: object) -> Row:
    return {'code': '00000', 'data': data}


@pytest.fixture
def api(monkeypatch: pytest.MonkeyPatch) -> Wire:
    return Wire(monkeypatch, 'bitget', 'api.bitget.com')


def test_product_and_public_ticker(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    api.reply(reply([PRODUCT]), reply([PRODUCT]), reply([TICKER]))
    assert run(PREFIX + 'market get-instrument --symbol BTCUSDT', '') == 0
    out = json.loads(capsys.readouterr().out)
    assert out['price_tick'] == '0.05'
    assert out['step'] == '0.0001'
    assert run(PREFIX + 'market get-ticker --symbol BTCUSDT', '') == 0
    assert all('ACCESS-KEY' not in c[2] for c in api.calls)


@pytest.mark.parametrize(
    'bad',
    [
        {'symbol': 'ETHUSDT'},
        {'symbolType': 'delivery'},
        {'offTime': '123'},
        {'symbolStatus': 'maintain'},
        {'pricePlace': '1e30'},
    ],
)
def test_wrong_product(api: Wire, bad: Row) -> None:
    api.reply(reply([PRODUCT | bad]))
    assert run(PREFIX + 'market get-instrument --symbol BTCUSDT', '') != 0


def test_auth(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    assert run(PREFIX + 'account get-permissions', '') == 1
    capsys.readouterr()
    api.login()
    api.reply(
        reply(KEY), reply([{'marginCoin': 'USDT', 'available': '123'}, {'marginCoin': 'BTC'}])
    )
    assert run(PREFIX + 'account get-permissions', '') == 0
    output = capsys.readouterr().out
    assert 'sensitive' not in output
    assert json.loads(output)['canTrade']
    assert run(PREFIX + 'account get-balance', '') == 0
    assert json.loads(capsys.readouterr().out)['data'] == [
        {'marginCoin': 'USDT', 'available': '123'}
    ]
    _, url, headers, _ = api.calls[-1]
    message = headers['ACCESS-TIMESTAMP'] + 'GET' + url.removeprefix('https://api.bitget.com')
    assert (
        headers['ACCESS-SIGN']
        == base64.b64encode(hmac.digest(b'fake-secret', message.encode(), 'sha256')).decode()
    )
    assert headers['ACCESS-PASSPHRASE'] == 'fake-pass'


@pytest.mark.parametrize(
    ('cmd', 'route', 'data'),
    [
        ('account get-positions', 'position/single-position', [ORDER]),
        ('account get-position-history', 'position/history-position', {'list': [ORDER]}),
        (
            'account get-bills',
            'account/bill',
            {'bills': [{'symbol': SYMBOL, 'coin': 'USDT'}, {'symbol': 'ETHUSDT', 'coin': 'USDT'}]},
        ),
        ('trade get-order --client-id customer', 'order/detail', ORDER),
        (
            'trade get-algo-order --algo-id 123',
            'order/orders-plan-pending',
            {'entrustedList': [PLAN]},
        ),
        (
            'trade get-open-orders --ordinary-only',
            'order/orders-pending',
            {'entrustedList': [ORDER]},
        ),
        ('trade get-open-algo-orders', 'order/orders-plan-pending', {'entrustedList': [PLAN]}),
        ('trade get-fills', 'order/fills', {'fillList': [ORDER]}),
        ('trade get-fill-history', 'order/fill-history', {'fillList': [ORDER]}),
    ],
)
def test_scoped_reads(
    api: Wire, cmd: str, route: str, data: object, capsys: pytest.CaptureFixture[str]
) -> None:
    api.login()
    api.reply(reply(data))
    assert run(PREFIX + cmd + ' --symbol BTCUSDT', '') == 0
    assert urlsplit(api.calls[-1][1]).path == '/api/v2/mix/' + route
    assert [r['symbol'] for r in json.loads(capsys.readouterr().out)['data']] == [SYMBOL]
    assert api.params()['productType'] == ['USDT-FUTURES']


def test_pending_and_pagination(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    api.login()
    api.reply(reply({'entrustedList': [ORDER]}), reply({'entrustedList': [PLAN]}))
    assert run(PREFIX + 'trade get-open-orders --symbol BTCUSDT', '') == 0
    assert len(json.loads(capsys.readouterr().out)['data']) == 2
    assert api.params()['planType'] == ['profit_loss']
    page = reply({'fillList': [ORDER] * 100, 'endId': '1'})
    api.reply(page, page)
    assert run(PREFIX + 'trade get-fill-history --symbol BTCUSDT', '') == 1
    assert api.params()['idLessThan'] == ['1']


def test_failure(api: Wire) -> None:
    api.login()
    for data in (
        reply(ORDER | {'symbol': 'ETHUSDT'}),
        reply(ORDER | {'orderId': '888'}),
        {'code': '40017'},
    ):
        api.reply(data)
        assert run(PREFIX + 'trade get-order --symbol BTCUSDT --order-id 123', '') == 1
