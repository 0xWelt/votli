import hmac
import json
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

import pytest

from votli.core import transport

from tests.helpers import run
from tests.rest_helpers import Wire


if TYPE_CHECKING:
    from votli.core.values import Row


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


DIRECTION = ' --symbol BTCUSDT --position-side short --margin-mode cross --unit base'
OPEN = (
    PREFIX + 'trade place-order' + DIRECTION + ' --side sell --quantity 0.002 --order-type market'
)
CLOSE = OPEN.replace('sell', 'buy')
STOP = PREFIX + 'trade place-algo-order' + DIRECTION + ' --quantity 0.002 --tp 90000'
BATCH = (
    PREFIX
    + 'trade place-batch-orders'
    + DIRECTION
    + ' --side sell --order 101000 0.002 --order 102000 0.002'
)
POSITION: Row = {
    'symbol': SYMBOL,
    'positionIdx': 2,
    'side': 'Sell',
    'size': '0.005',
    'positionStatus': 'Normal',
    'isReduceOnly': False,
}
EXISTING = ORDER | {'orderType': 'Limit', 'positionIdx': 2, 'reduceOnly': False, 'cumExecQty': '0'}
TRIGGER = EXISTING | {
    'orderStatus': 'Untriggered',
    'stopOrderType': 'Stop',
    'orderType': 'Market',
    'side': 'Buy',
    'triggerDirection': 2,
    'reduceOnly': True,
}


@pytest.fixture
def ready(api: Wire, monkeypatch: pytest.MonkeyPatch) -> Wire:
    from votli.products.derivatives.orders import Orders

    ids = iter(['order1', 'order2'])
    monkeypatch.setattr(Orders, 'new_id', staticmethod(lambda: next(ids)))
    api.login()
    api.reply(page(PRODUCT), page(TICKER), reply(KEY))
    return api


def account(api: Wire) -> None:
    api.reply(reply({'marginMode': 'REGULAR_MARGIN'}), page(POSITION))


def accepted() -> Row:
    return reply({'orderId': 'exchange-1', 'orderLinkId': 'order1'})


@pytest.mark.parametrize(
    ('cmd', 'route', 'expected'),
    [
        (
            OPEN,
            'create',
            {
                'positionIdx': 2,
                'side': 'Sell',
                'orderType': 'Market',
                'qty': '0.002',
                'reduceOnly': False,
            },
        ),
        (
            CLOSE,
            'create',
            {'positionIdx': 2, 'side': 'Buy', 'orderType': 'Market', 'reduceOnly': True},
        ),
        (
            OPEN + ' --tp 90000 --sl 110000',
            'create',
            {
                'takeProfit': '90000',
                'stopLoss': '110000',
                'tpslMode': 'Partial',
                'slTriggerBy': 'LastPrice',
            },
        ),
        (
            STOP + ' --tp-type mark',
            'create',
            {
                'triggerPrice': '90000',
                'triggerBy': 'MarkPrice',
                'reduceOnly': True,
                'side': 'Buy',
                'triggerDirection': 2,
            },
        ),
        (
            STOP + ' --sl 110000',
            'trading-stop',
            {
                'tpslMode': 'Partial',
                'tpSize': '0.002',
                'slSize': '0.002',
                'takeProfit': '90000',
                'stopLoss': '110000',
            },
        ),
    ],
)
def test_bybit_submission(
    ready: Wire, cmd: str, route: str, expected: Row, capsys: pytest.CaptureFixture[str]
) -> None:
    account(ready)
    ready.reply(reply({}) if route == 'trading-stop' else accepted())
    assert run(cmd) == 0
    out = json.loads(capsys.readouterr().out)
    assert out['status'] == 'accepted'
    assert out['events'][0]['status'] == 'preview'
    assert ready.body().items() >= expected.items()
    method, url, headers, payload = ready.calls[-1]
    assert method == 'POST'
    assert url.endswith('/' + route)
    assert len([i for i in ready.calls if i[0] == 'POST']) == 1
    msg = (headers['X-BAPI-TIMESTAMP'] + 'fake-key5000').encode() + payload
    assert headers['X-BAPI-SIGN'] == hmac.digest(b'fake-secret', msg, 'sha256').hex()
    if route == 'trading-stop':
        assert (
            out['results'][0]['lookup']
            == 'vt --venue bybit trade get-open-algo-orders --symbol BTCUSDT'
        )
        assert 'orderLinkId' not in ready.body()


@pytest.mark.parametrize(
    ('cmd', 'record', 'route'),
    [
        ('cancel-order --symbol BTCUSDT --order-ids abc-123', EXISTING, 'cancel'),
        ('amend-order --symbol BTCUSDT --order-id abc-123 --price 101000', EXISTING, 'amend'),
        ('cancel-algo-order --symbol BTCUSDT --algo-id abc-123', TRIGGER, 'cancel'),
        (
            'amend-algo-order' + DIRECTION + ' --quantity 0.001 --tp 92000 --algo-id abc-123',
            TRIGGER,
            'amend',
        ),
    ],
)
def test_modify(ready: Wire, cmd: str, record: Row, route: str) -> None:
    if cmd.startswith('amend-algo'):
        account(ready)
    ready.reply(page(record), reply({'orderId': 'abc-123'}))
    assert run(PREFIX + 'trade ' + cmd) == 0
    assert ready.calls[-1][1].endswith('/' + route)
    assert ready.body()['orderId'] == 'abc-123'


@pytest.mark.parametrize(
    ('response', 'code'),
    [
        (OSError('mock timeout'), 6),
        ({'retCode': 10000}, 6),
        ({'retCode': 10014}, 6),
        ({'retCode': 110007}, 4),
        (reply({'orderId': 'abc', 'orderLinkId': 'mismatch'}), 6),
        (reply({}), 6),
        (transport.Response(503, b'{}'), 6),
        (transport.Response(200, b'{"retCode":0,"retCode":1}'), 6),
    ],
)
def test_uncertain_write(
    ready: Wire, response: object, code: int, capsys: pytest.CaptureFixture[str]
) -> None:
    account(ready)
    ready.reply(response)
    assert run(OPEN) == code
    result = json.loads(capsys.readouterr().out)
    assert result['status'] == ('unknown' if code == 6 else 'rejected')
    assert len([c for c in ready.calls if c[0] == 'POST']) == 1
    if code == 6:
        assert result['results'][0]['lookup'].endswith('--client-id order1')


def test_partial_batch(ready: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    account(ready)
    ready.reply(
        reply({'list': [{'orderId': 'a', 'orderLinkId': 'order1'}, {'orderLinkId': 'order2'}]})
        | {'retExtInfo': {'list': [{'code': 0}, {'code': 110007}]}}
    )
    assert run(BATCH) == 5
    assert [v['status'] for v in json.loads(capsys.readouterr().out)['results']] == [
        'accepted',
        'rejected',
    ]
    assert ready.calls[-1][1].endswith('/create-batch')
    items = ready.body()['request']
    assert isinstance(items, list)
    assert len(items) == 2


@pytest.mark.parametrize(
    'bad', [{'positionIdx': 0}, {'size': '0.001'}, {'positionStatus': 'Liq'}, {'side': 'Buy'}]
)
def test_no_excess_close(ready: Wire, bad: Row) -> None:
    ready.reply(reply({'marginMode': 'REGULAR_MARGIN'}), page(POSITION | bad))
    assert run(CLOSE) != 0
    assert all(c[0] == 'GET' for c in ready.calls)


def test_unsupported_before_io(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    assert run(OPEN + ' --tp-pct 10') == 3
    assert json.loads(capsys.readouterr().out)['error']['capability'] == 'dynamic_protection'
    assert not api.calls


def test_public_check(api: Wire) -> None:
    api.reply(page(PRODUCT), page(TICKER))
    assert run(OPEN.replace('0.002', '0.0021'), '--check') != 0
    assert all('X-BAPI-API-KEY' not in c[2] for c in api.calls)


@pytest.mark.parametrize('kind', ['attached', 'paired', 'single'])
def test_limit_stops(ready: Wire, kind: str, capsys: pytest.CaptureFixture[str]) -> None:
    account(ready)
    cmd = OPEN + ' --tp 90000' if kind == 'attached' else STOP
    if kind != 'single':
        cmd += ' --sl 110000 --sl-type last'
    ready.reply(reply({}) if kind == 'paired' else accepted())
    assert run(cmd + ' --tp-type mark --tp-limit 90500') == 0
    data = json.loads(capsys.readouterr().out)
    assert data['protectionScope'] == ('attached' if kind == 'attached' else 'position')
    assert data['protectionVerified'] is False
    body = ready.body()
    if kind == 'single':
        assert body['orderType'] == 'Limit'
        assert body['price'] == '90500'
        assert body['reduceOnly'] is True
        assert body['triggerBy'] == 'MarkPrice'
    else:
        assert body['tpslMode'] == 'Partial'
        assert body['tpOrderType'] == 'Limit'
        assert body['tpLimitPrice'] == '90500'
        assert body['slOrderType'] == 'Market'
        assert body['tpTriggerBy'] == 'MarkPrice'
        assert body['slTriggerBy'] == 'LastPrice'
    assert sum(c[0] == 'POST' for c in ready.calls) == 1


BATCH_STOPS = (
    PREFIX
    + 'trade place-batch-algo-orders'
    + DIRECTION
    + ' --trigger-type mark --order tp 90000 0.002 --order sl 110000 0.003 110050'
)


@pytest.mark.parametrize('case', ['accepted', 'partial', 'timeout', 'duplicate'])
def test_native_batch_stops(ready: Wire, case: str, capsys: pytest.CaptureFixture[str]) -> None:
    account(ready)
    second = {'orderId': 'def', 'orderLinkId': 'order2'}
    if case == 'partial':
        second.pop('orderId')
    if case == 'duplicate':
        second['orderId'] = 'abc'
    response = reply({'list': [{'orderId': 'abc', 'orderLinkId': 'order1'}, second]}) | {
        'retExtInfo': {'list': [{'code': 0}, {'code': 110007 if case == 'partial' else 0}]}
    }
    ready.reply(page(PRODUCT), page(TICKER), TimeoutError() if case == 'timeout' else response)
    assert run(BATCH_STOPS) == {'accepted': 0, 'partial': 5, 'timeout': 6, 'duplicate': 6}[case]
    assert not ready.queue
    out = json.loads(capsys.readouterr().out)
    assert out['events'][0]['linked'] is False
    assert len(out['results']) == 2
    for item in out['results']:
        if item['status'] in ('accepted', 'unknown'):
            assert 'get-algo-order' in item['lookup']
    assert sum(c[0] == 'POST' for c in ready.calls) == 1
    assert ready.calls[-1][1].endswith('/v5/order/create-batch')
    requests = ready.body()['request']
    assert isinstance(requests, list)
    assert len(requests) == 2
    assert all(
        r['reduceOnly'] is True
        and r['side'] == 'Buy'
        and r['positionIdx'] == 2
        and r['triggerBy'] == 'MarkPrice'
        for r in requests
    )
    assert requests[0]['triggerDirection'] == 2
    assert requests[0]['orderType'] == 'Market'
    assert requests[1]['triggerDirection'] == 1
    assert requests[1]['price'] == '110050'


def test_batch_size_exceeds_position(ready: Wire) -> None:
    account(ready)
    assert run(BATCH_STOPS.replace('0.003', '0.004')) == 1
    assert all(i[0] == 'GET' for i in ready.calls)


def test_batch_stale_trigger(ready: Wire) -> None:
    account(ready)
    ready.reply(page(PRODUCT), page(TICKER | {'markPrice': '88000'}))
    assert run(BATCH_STOPS) == 1
    assert all(i[0] == 'GET' for i in ready.calls)


def test_wrong_batch_intent(api: Wire) -> None:
    assert run(BATCH_STOPS.replace('bybit', 'binance')) == 3
    assert run(BATCH_STOPS + ' --order tp 40000 0.001' * 9) == 3
    for invalid in [
        BATCH_STOPS.replace('--unit base', ''),
        BATCH_STOPS.replace(' sl ', ' oco '),
        BATCH_STOPS.replace('0.002', '0'),
    ]:
        with pytest.raises(SystemExit) as error:
            run(invalid)
        assert error.value.code == 2
    assert not api.calls


BYBIT_END = 1_800_000_000_000
PAST: Row = ORDER | {
    'qty': '2',
    'cumExecQty': '1',
    'side': 'Sell',
    'orderStatus': 'PartiallyFilled',
    'createdTime': str(BYBIT_END - 2),
    'updatedTime': str(BYBIT_END - 1),
    'extra': 'hidden',
}


@pytest.fixture
def timeline(api: Wire, monkeypatch: pytest.MonkeyPatch) -> Wire:
    api.login()
    monkeypatch.setattr(
        'votli.products.order_history.recent', lambda: (BYBIT_END - 7 * 86_400_000, BYBIT_END)
    )
    return api


@pytest.mark.parametrize(
    ('product', 'symbol', 'settle'),
    [('usdt_perpetual', 'BTCUSDT', 'USDT'), ('usdc_perpetual', 'BTCPERP', 'USDC')],
)
@pytest.mark.parametrize('algo', [False, True])
def test_history_families(
    timeline: Wire,
    product: str,
    symbol: str,
    settle: str,
    algo: bool,
    capsys: pytest.CaptureFixture[str],
) -> None:
    item = PAST | {
        'symbol': symbol,
        'settleCoin': settle,
        'stopOrderType': 'StopLoss' if algo else 'UNKNOWN',
    }
    timeline.reply(
        page(item, cursor='a%2Bb'),
        page(item | {'orderId': 'b'}),
        page(
            item
            | {'orderId': 'c', 'orderStatus': 'Cancelled', 'createdTime': str(BYBIT_END - 86400000)}
        ),
    )
    cmd = 'get-algo-order-history' if algo else 'get-order-history'
    assert run(PREFIX + f'--product {product} trade {cmd} --symbol {symbol}', '') == 0
    report = json.loads(capsys.readouterr().out)
    assert report['count'] == 3
    assert report['settle'] == settle
    assert report['data'][-1]['algoId' if algo else 'ordId'] == 'c'
    assert report['data'][0]['state'] == 'PartiallyFilled'
    assert 'hidden' not in str(report)
    assert '24 hours' in report['warning']
    assert all(
        m == 'GET' and urlsplit(u).path == '/v5/order/history' for m, u, _, _ in timeline.calls
    )
    assert timeline.params(1)['cursor'] == ['a+b']
    assert timeline.params(0)['orderFilter'] == ['StopOrder' if algo else 'Order']
    assert 'orderStatus' not in timeline.params(0)
    assert timeline.params(2)['orderStatus'] == ['Cancelled,Rejected,Deactivated']
    assert 'cursor' not in timeline.params(2)
    assert timeline.params(2)['startTime'] == [str(BYBIT_END - 86_400_000)]


@pytest.mark.parametrize(
    'pages',
    [
        [page(PAST, PAST)],
        [page(PAST | {'symbol': 'BTCPERP'})],
        [page(PAST | {'settleCoin': 'USDC'})],
        [page(PAST | {'stopOrderType': 'StopLoss'})],
        [page(PAST | {'createdTime': str(BYBIT_END)})],
        [page(PAST | {'updatedTime': 'invalid'}), page()],
        [page(PAST | {'cumExecQty': '3'})],
        [page(PAST | {'orderStatus': '???'})],
        [
            page(PAST),
            page(
                PAST
                | {
                    'orderId': 'c',
                    'orderStatus': 'Rejected',
                    'createdTime': str(BYBIT_END - 86_400_001),
                }
            ),
        ],
        [page(PAST), page(PAST | {'orderStatus': 'Cancelled'})],
        [page(PAST), page(PAST | {'orderId': 'c'})],
        [page(PAST, cursor='c'), page(PAST | {'orderId': 'c'}, cursor='c')],
    ],
)
def test_refuse_inconsistent_order_timeline(timeline: Wire, pages: list[Row]) -> None:
    timeline.reply(*pages)
    assert run(PREFIX + 'trade get-order-history --symbol BTCUSDT --export-dir .', '') == 1
    assert not list(Path('.').glob('vt-*.json'))
