import base64
import hmac
import json
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

import pytest

from tests.helpers import run
from tests.rest_helpers import Wire


if TYPE_CHECKING:
    from votli.core.values import Row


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
    'force': 'gtc',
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
    api.reply(
        reply({'entrustedList': [ORDER]}),
        reply({'entrustedList': [PLAN]}),
        reply({'entrustedList': [PLAN | {'orderId': '124', 'planType': 'normal_plan'}]}),
    )
    assert run(PREFIX + 'trade get-open-orders --symbol BTCUSDT', '') == 0
    assert len(json.loads(capsys.readouterr().out)['data']) == 3
    assert api.params(-2)['planType'] == ['profit_loss']
    assert api.params()['planType'] == ['normal_plan']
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


DIR = ' --symbol BTCUSDT --position-side short --margin-mode cross --unit base'
OPEN = PREFIX + 'trade place-order' + DIR + ' --side sell --quantity 0.002 --order-type market'
BATCH = (
    PREFIX
    + 'trade place-batch-orders'
    + DIR
    + ' --side sell --order 101000 0.002 --order 102000 0.002'
)
STOP = PREFIX + 'trade place-algo-order' + DIR + ' --quantity 0.002 --tp 90000 --tp-type mark'
AMEND = (
    PREFIX
    + 'trade amend-order --symbol BTCUSDT --order-id 123 --unit base --price 95000 --quantity 0.002'
)
ACCOUNT: Row = {'marginCoin': 'USDT', 'posMode': 'hedge_mode', 'marginMode': 'crossed'}
POS: Row = ACCOUNT | {'symbol': SYMBOL, 'holdSide': 'short', 'available': '0.005', 'total': '0.009'}


@pytest.fixture
def ready(api: Wire, monkeypatch: pytest.MonkeyPatch) -> Wire:
    from votli.products.derivatives.orders import Orders

    ids = iter(['cl1', 'cl2'])
    monkeypatch.setattr(Orders, 'new_id', staticmethod(lambda: next(ids)))
    api.login()
    api.reply(reply([PRODUCT]), reply([TICKER]), reply(KEY), reply(ACCOUNT))
    return api


@pytest.mark.parametrize(
    ('pos', 'side', 'effect', 'native'),
    [
        ('long', 'buy', 'open', 'buy'),
        ('long', 'sell', 'close', 'buy'),
        ('short', 'sell', 'open', 'sell'),
        ('short', 'buy', 'close', 'sell'),
    ],
)
def test_wire_side(
    ready: Wire, pos: str, side: str, effect: str, native: str, capsys: pytest.CaptureFixture[str]
) -> None:
    if effect == 'close':
        ready.reply(reply([POS | {'holdSide': pos}]))
    ready.reply(reply({'orderId': '125', 'clientOid': 'cl1'}))
    cmd = OPEN.replace('short', pos).replace('sell', side)
    assert run(cmd) == 0
    assert json.loads(capsys.readouterr().out)['effect'] == effect
    method, url, headers, body = ready.calls[-1]
    assert method == 'POST'
    assert url.endswith('/order/place-order')
    msg = (headers['ACCESS-TIMESTAMP'] + 'POST/api/v2/mix/order/place-order').encode() + body
    assert (
        headers['ACCESS-SIGN']
        == base64.b64encode(hmac.digest(b'fake-secret', msg, 'sha256')).decode()
    )
    assert ready.body()['side'] == native
    assert ready.body()['tradeSide'] == effect
    assert ready.body()['marginMode'] == 'crossed'
    assert 'reduceOnly' not in ready.body()


def test_fixed_attached(ready: Wire) -> None:
    ready.reply(reply({'orderId': '123', 'clientOid': 'cl1'}))
    assert run(OPEN + ' --tp 90000 --sl 110000') == 0
    assert ready.body()['presetStopSurplusPrice'] == '90000'
    assert ready.body()['presetStopLossPrice'] == '110000'


def test_no_combinations(api: Wire) -> None:
    for cmd in (OPEN + ' --sl-pct 4', STOP + ' --sl 110000', AMEND.replace('--price 95000', '')):
        assert run(cmd) == 3
    assert not api.calls


@pytest.mark.parametrize(
    ('command', 'endpoint'),
    [
        (STOP, 'place-tpsl-order'),
        (STOP.replace('place-algo', 'amend-algo') + ' --algo-id 123', 'modify-tpsl-order'),
    ],
)
def test_tpsl(ready: Wire, command: str, endpoint: str) -> None:
    ready.reply(reply([POS]))
    if 'amend' in command:
        ready.reply(reply({'entrustedList': [PLAN]}))
    ready.reply(reply({'orderId': '123', 'clientOid': 'cl1'}))
    assert run(command) == 0
    assert ready.calls[-1][1].endswith('/order/' + endpoint)
    assert ready.body()['triggerType'] == 'mark_price'
    assert ready.body()['executePrice'] == '0'


@pytest.mark.parametrize('algo', [True, False])
def test_targeted_cancel(ready: Wire, *, algo: bool) -> None:
    if algo:
        ready.reply(
            reply({'entrustedList': [PLAN]}),
            reply({'successList': [{'orderId': '123'}], 'failureList': []}),
        )
        cmd = 'cancel-algo-order --algo-id 123'
    else:
        ready.reply(reply(ORDER), reply({'orderId': '123'}))
        cmd = 'cancel-order --order-ids 123'
    assert run(PREFIX + 'trade ' + cmd + ' --symbol BTCUSDT') == 0
    if algo:
        assert ready.body()['planType'] == 'profit_plan'
        assert ready.body()['orderIdList'] == [{'orderId': '123'}]
    else:
        assert ready.body()['orderId'] == '123'


def test_replacement_id(ready: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    ready.reply(reply(ORDER), reply({'clientOid': 'cl1', 'orderId': ''}))
    assert run(AMEND) == 0
    assert ready.body()['newClientOid'] == 'cl1'
    result = json.loads(capsys.readouterr().out)['results'][0]
    assert result['lookup'].endswith('--client-id cl1')
    assert result['previousOrdId'] == '123'


def test_preserve_protection(ready: Wire) -> None:
    ready.reply(reply(ORDER | {'presetStopLossPrice': '110000'}))
    assert run(AMEND) == 3
    assert all(v[0] == 'GET' for v in ready.calls)


def test_no_overclose(ready: Wire) -> None:
    ready.reply(reply([POS | {'available': '0.001'}]))
    assert run(OPEN.replace('sell', 'buy')) == 1
    assert all(v[0] == 'GET' for v in ready.calls)


@pytest.mark.parametrize(
    ('data', 'code'),
    [
        (
            {
                'successList': [{'clientOid': 'cl2', 'orderId': '321'}],
                'failureList': [{'clientOid': 'cl1', 'errorCode': '40762'}],
            },
            5,
        ),
        ({'successList': [{'clientOid': 'cl2', 'orderId': '321'}], 'failureList': []}, 6),
        (
            {
                'successList': [
                    {'clientOid': 'cl1', 'orderId': '123'},
                    {'clientOid': 'cl1', 'orderId': '321'},
                ],
                'failureList': [],
            },
            6,
        ),
    ],
)
def test_batch_receipt(
    ready: Wire, data: Row, code: int, capsys: pytest.CaptureFixture[str]
) -> None:
    ready.reply(reply(data))
    assert run(BATCH) == code
    assert ready.calls[-1][1].endswith('/order/batch-place-order')
    results = json.loads(capsys.readouterr().out)['results']
    assert results[0]['status'] == ('rejected' if code == 5 else 'unknown')


@pytest.mark.parametrize(
    ('response', 'rc'),
    [
        (OSError(), 6),
        ({'code': '40017'}, 4),
        ({'code': '40010'}, 6),
        (reply({'orderId': '123', 'clientOid': 'other'}), 6),
    ],
)
def test_receipt_failure(ready: Wire, response: object, rc: int) -> None:
    ready.reply(response)
    assert run(OPEN) == rc
    assert len([c for c in ready.calls if c[0] == 'POST']) == 1


@pytest.mark.parametrize('force', ['post_only', None])
def test_no_implicit_gtc_replacement(ready: Wire, force: str | None) -> None:
    ready.reply(reply(ORDER | {'force': force}))
    assert run(AMEND) == 3
    assert all(c[0] == 'GET' for c in ready.calls)


@pytest.mark.parametrize('attached', [True, False])
def test_limit_stops(ready: Wire, *, attached: bool) -> None:
    if not attached:
        ready.reply(reply([POS]))
    ready.reply(reply({'orderId': '123', 'clientOid': 'cl1'}))
    cmd = OPEN + ' --tp 90000 --sl 110000 --sl-limit 110500' if attached else STOP
    assert run(cmd + ' --tp-limit 89900') == 0
    body = ready.body()
    if attached:
        assert body['presetStopSurplusExecutePrice'] == '89900'
        assert body['presetStopLossExecutePrice'] == '110500'
    else:
        assert body['executePrice'] == '89900'
        assert body['triggerType'] == 'mark_price'


NOW = 1_800_000_000_000
HISTORICAL: Row = ORDER | {
    'status': 'canceled',
    'size': '2',
    'baseVolume': '0.25',
    'cTime': str(NOW - 5),
    'uTime': str(NOW - 1),
    'private': 'ignored',
}


@pytest.fixture
def timeline(api: Wire, monkeypatch: pytest.MonkeyPatch) -> Wire:
    api.login()
    monkeypatch.setattr('votli.products.order_history.recent', lambda: (NOW - 604800000, NOW))
    return api


@pytest.mark.parametrize(('symbol', 'settle'), [('BTCUSDT', 'USDT'), ('BTCPERP', 'USDC')])
def test_bitget_completed_orders(
    timeline: Wire, symbol: str, settle: str, capsys: pytest.CaptureFixture[str]
) -> None:
    item = HISTORICAL | {'symbol': symbol.lower(), 'marginCoin': settle.lower()}
    timeline.reply(
        reply(
            {
                'entrustedList': [item | {'orderId': str(i)} for i in range(200, 100, -1)],
                'endId': '101',
            }
        ),
        reply(
            {'entrustedList': [item | {'orderId': '100', 'status': 'filled', 'baseVolume': '2'}]}
        ),
    )
    assert (
        run(
            PREFIX
            + f'--product {settle.lower()}_perpetual trade get-order-history --symbol {symbol}',
            '',
        )
        == 0
    )
    report = json.loads(capsys.readouterr().out)
    assert report['count'] == 101
    assert report['settle'] == settle
    assert report['data'][0]['state'] == 'canceled'
    assert report['data'][0]['baseVolume'] == '0.25'
    assert 'ignored' not in str(report)
    assert all(
        m == 'GET' and urlsplit(u).path == '/api/v2/mix/order/orders-history'
        for m, u, _, _ in timeline.calls
    )
    assert timeline.params(1)['idLessThan'] == ['101']
    assert timeline.params(1)['endTime'] == [str(NOW - 1)]
    assert timeline.params(0)['productType'] == [settle + '-FUTURES']
    assert timeline.params(0)['symbol'] == [symbol]


@pytest.mark.parametrize(
    'items',
    [
        [HISTORICAL, HISTORICAL],
        [HISTORICAL | {'marginCoin': 'USDC'}],
        [HISTORICAL | {'symbol': 'BTCPERP'}],
        [HISTORICAL | {'productType': 'USDC-FUTURES'}],
        [HISTORICAL | {'baseVolume': '3'}],
        [HISTORICAL | {'status': 'live'}],
        [HISTORICAL | {'cTime': str(NOW)}],
        [HISTORICAL | {'orderId': str(i)} for i in range(100)],
    ],
)
def test_abort_bad_archive(timeline: Wire, items: list[Row]) -> None:
    timeline.reply(reply({'entrustedList': items, 'endId': 'wrong'}))
    assert run(PREFIX + 'trade get-order-history --symbol BTCUSDT --export-dir .', '') == 1
    assert not list(Path('.').glob('vt-*.json'))
