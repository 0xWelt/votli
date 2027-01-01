import hashlib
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
    'is_close': False,
}
PLAN: Row = {
    'order_type': 'plan-close-short-position',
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
    if cmd == 'account get-positions':
        api.reply(ACCOUNT)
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


DIRECTION = SUFFIX + ' --position-side short --margin-mode cross --unit contract'
OPEN = PREFIX + 'trade place-order' + DIRECTION + ' --side sell --quantity 1.5 --order-type market'
BATCH = (
    PREFIX
    + 'trade place-batch-orders'
    + DIRECTION
    + ' --side sell --order 2010 1.5 --order 2020 1.7'
)
STOP = PREFIX + 'trade place-algo-order' + DIRECTION + ' --quantity 1.5 --sl 2100 --sl-type mark'
AMEND = PREFIX + 'trade amend-order' + SUFFIX + ' --order-id 123 --quantity 1.1 --price 2000'
CANCEL = PREFIX + 'trade cancel-order' + SUFFIX + ' --order-ids 123'
SHORT = [POS]
LONG = [POS | {'mode': 'dual_long', 'size': '4.1'}]


@pytest.fixture
def ready(api: Wire, monkeypatch: pytest.MonkeyPatch) -> Wire:
    from votli.exchanges.gate.trade import GateOrders

    ids = iter(['t-client.1', 't-client.2'])
    monkeypatch.setattr(GateOrders, 'new_id', staticmethod(lambda: next(ids)))
    api.login()
    api.reply(PRODUCT, [TICKER], ACCOUNT)
    return api


@pytest.mark.parametrize(
    ('pos', 'side', 'quantity', 'effect'),
    [
        ('short', 'sell', '-1.5', 'open'),
        ('long', 'buy', '1.5', 'open'),
        ('short', 'buy', '1.5', 'close'),
        ('long', 'sell', '-1.5', 'close'),
    ],
)
def test_signed_contract_sizing(
    ready: Wire, capsys: pytest.CaptureFixture[str], pos: str, side: str, quantity: str, effect: str
) -> None:
    ready.reply(
        SHORT if pos == 'short' else LONG,
        transport.Response(
            201,
            json.dumps(
                ORDER | {'size': quantity, 'price': '0', 'is_reduce_only': effect == 'close'}
            ).encode(),
        ),
    )
    assert run(OPEN.replace('short', pos).replace('sell', side)) == 0
    assert json.loads(capsys.readouterr().out)['effect'] == effect
    assert [c[0] for c in ready.calls] == ['GET'] * 4 + ['POST']
    verify_signature(ready.calls[-1])
    assert ready.body() == {
        'contract': SYMBOL,
        'size': quantity,
        'text': 't-client.1',
        'price': '0',
        'tif': 'ioc',
        'reduce_only': effect == 'close',
    }


def test_no_emulated_stops(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    for cmd, cap in (
        (STOP + ' --tp 1800', 'oco'),
        (OPEN + ' --sl-pct 8', 'dynamic_protection'),
        (BATCH + ' --order 2100 1' * 9, 'batch_limit'),
        (CANCEL + ' ' + ' '.join(str(i) for i in range(1, 21)), 'cancel_limit'),
    ):
        assert run(cmd) == 3
        assert json.loads(capsys.readouterr().out)['error']['capability'] == cap
    assert not api.calls


def test_fixed_attach(ready: Wire) -> None:
    ready.reply(SHORT, ORDER)
    assert run(OPEN.replace('market', 'limit --price 2010') + ' --tp 1800 --sl 2200') == 0
    assert ready.body()['tif'] == 'gtc'
    assert ready.body()['tpsl_tp_trigger_price'] == '1800'
    assert ready.body()['tpsl_sl_trigger_price'] == '2200'


@pytest.mark.parametrize(
    ('row', 'status'),
    [
        (ORDER | {'succeeded': True, 'text': 't-client.2', 'id': 124}, 0),
        ({'succeeded': False, 'label': 'INSUFFICIENT_AVAILABLE'}, 5),
        (ORDER | {'succeeded': True}, 6),
        (ORDER | {'succeeded': True, 'text': 't-client.2'}, 6),
        ({'succeeded': 'true'}, 6),
    ],
)
def test_native_batch(ready: Wire, row: Row, status: int) -> None:
    ready.reply(SHORT, [ORDER | {'succeeded': True}, row])
    assert run(BATCH + ' 1800 2200') == status
    assert ready.calls[-1][1].endswith('/batch_orders')
    assert [c[0] for c in ready.calls].count('POST') == 1
    payload = json.loads(ready.calls[-1][3])
    assert payload[1]['size'] == '-1.7'
    assert payload[1]['tpsl_sl_trigger_price'] == '2200'


@pytest.mark.parametrize(
    ('pos', 'kind', 'price', 'rule'),
    [
        ('short', 'sl', '2100', 1),
        ('long', 'tp', '2100', 1),
        ('short', 'tp', '1900', 2),
        ('long', 'sl', '1900', 2),
    ],
)
def test_native_triggers(
    ready: Wire, capsys: pytest.CaptureFixture[str], pos: str, kind: str, price: str, rule: int
) -> None:
    ready.reply(
        LONG if pos == 'long' else SHORT, transport.Response(201, b'{"id_string":"321","id":321}')
    )
    assert run(STOP.replace('short', pos).replace('--sl', '--' + kind).replace('2100', price)) == 0
    result = json.loads(capsys.readouterr().out)['results'][0]
    assert (
        result['lookup'] == f'vt --venue gate trade get-algo-order --symbol {SYMBOL} --algo-id 321'
    )
    assert ready.body() == {
        'initial': {
            'contract': SYMBOL,
            'amount': '-1.5' if pos == 'long' else '1.5',
            'price': '0',
            'tif': 'ioc',
            'reduce_only': True,
        },
        'trigger': {'price': price, 'price_type': 1, 'rule': rule, 'strategy_type': 0},
        'order_type': f'plan-close-{pos}-position',
    }


def test_amend_trigger(ready: Wire) -> None:
    ready.reply(SHORT, PLAN, {'id': 123})
    assert run(STOP.replace('place-algo', 'amend-algo') + ' --algo-id 123') == 0
    assert ready.calls[-1][0] == 'PUT'
    assert ready.calls[-1][1].endswith('/price_orders/amend/123')
    assert ready.body() == {
        'order_id': 123,
        'amount': '1.5',
        'trigger_price': '2100',
        'price_type': 1,
    }


@pytest.mark.parametrize(
    'change',
    [
        {'order_type': 'plan-close-long-position'},
        {'trigger': {'rule': 2, 'strategy_type': 0}},
        {'status': 'finished'},
    ],
)
def test_no_retarget(ready: Wire, change: Row) -> None:
    ready.reply(SHORT, PLAN | change)
    assert run(STOP.replace('place-algo', 'amend-algo') + ' --algo-id 123') == 1
    assert all(c[0] == 'GET' for c in ready.calls)


def test_amend_total_size(ready: Wire) -> None:
    ready.reply(ORDER | {'left': '-1.1'}, ORDER | {'size': '-1.1', 'price': '2000'})
    assert run(AMEND) == 0
    assert ready.calls[-1][0] == 'PUT'
    assert ready.body() == {'price': '2000', 'size': '-1.1'}


@pytest.mark.parametrize(
    'change',
    [
        {'left': '-0.4'},
        {'is_close': True},
        {'size': '-1', 'left': '-1', 'is_reduce_only': True},
        {'contract': 'BTC_USDT'},
        {'id': 234},
    ],
)
def test_no_implicit_cancel(ready: Wire, change: Row) -> None:
    ready.reply(ORDER | change)
    assert run(AMEND) == 1
    assert all(c[0] == 'GET' for c in ready.calls)


@pytest.mark.parametrize('algo', [True, False])
def test_targeted_cancel(ready: Wire, *, algo: bool) -> None:
    detail = PLAN if algo else ORDER
    ready.reply(detail, detail | {'status': 'finished', 'finish_as': 'cancelled'})
    assert (
        run(PREFIX + 'trade cancel-algo-order' + SUFFIX + ' --algo-id 123' if algo else CANCEL) == 0
    )
    assert ready.calls[-1][0] == 'DELETE'
    assert ready.calls[-1][1].endswith('/price_orders/123' if algo else '/orders/123')


def test_multiple_cancel(ready: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    ready.reply(
        ORDER,
        ORDER | {'id': 234},
        [{'id': '234', 'succeeded': False}, {'id': '123', 'succeeded': True}],
    )
    assert run(CANCEL + ' 234') == 5
    assert [i['status'] for i in json.loads(capsys.readouterr().out)['results']] == [
        'accepted',
        'rejected',
    ]
    assert ready.calls[-1][1].endswith('/batch_cancel_orders')
    assert json.loads(ready.calls[-1][3]) == ['123', '234']


@pytest.mark.parametrize(
    'change',
    [{'mode': 'dual_long'}, {'size': '-0.5'}, {'size': '1.5'}, {'pos_margin_mode': 'isolated'}],
)
def test_no_excess_reduction(ready: Wire, change: Row) -> None:
    ready.reply([POS | change])
    assert run(OPEN.replace('sell', 'buy')) == 1
    assert all(c[0] == 'GET' for c in ready.calls)


def test_no_split_mode(api: Wire) -> None:
    api.login()
    api.reply(PRODUCT, [TICKER], ACCOUNT | {'position_mode': 'dual_plus'})
    assert run(OPEN) == 3
    assert all(c[0] == 'GET' for c in api.calls)


@pytest.mark.parametrize(
    ('reply', 'code'),
    [
        (OSError(), 6),
        (transport.Response(400, b'{"label":"INVALID_ARGUMENT"}'), 4),
        (transport.Response(503, b'{"label":"INVALID_ARGUMENT"}'), 6),
        ({'id': 123, 'id_string': '456'}, 6),
    ],
)
def test_trigger_receipt(
    ready: Wire, capsys: pytest.CaptureFixture[str], reply: object, code: int
) -> None:
    ready.reply(SHORT, reply)
    assert run(STOP) == code
    assert [c[0] for c in ready.calls].count('POST') == 1
    result = json.loads(capsys.readouterr().out)['results'][0]
    if code == 6:
        assert result['lookup'] == f'vt --venue gate trade get-open-algo-orders --symbol {SYMBOL}'


def test_rejected_preflight_did_not_send_order(
    api: Wire, capsys: pytest.CaptureFixture[str]
) -> None:
    api.login()
    api.reply(PRODUCT, [TICKER], transport.Response(401, b'{"label":"INVALID_KEY"}'))
    assert run(OPEN) == 1
    data = json.loads(capsys.readouterr().out)
    assert data['status'] == data['results'][0]['status'] == 'not_sent'
    assert all(c[0] == 'GET' for c in api.calls)


@pytest.mark.parametrize(
    ('size', 'confirmed', 'code'),
    [('1.5', True, 0), ('1.5', False, 6), ('-1.5', True, 6), ('0.5', True, 6)],
)
def test_reduce_receipt(ready: Wire, size: str, code: int, *, confirmed: bool) -> None:
    ready.reply(SHORT, ORDER | {'size': size, 'is_reduce_only': confirmed})
    assert run(OPEN.replace('sell', 'buy') + ' --reduce-only') == code
    assert ready.body()['reduce_only'] is True
    assert ready.body()['size'] == '1.5'
    assert sum(c[0] == 'POST' for c in ready.calls) == 1


def test_limit_stop(ready: Wire) -> None:
    ready.reply(SHORT, {'id': 233})
    assert run(STOP + ' --sl-limit 2110') == 0
    assert ready.body()['initial'] == {
        'contract': SYMBOL,
        'amount': '1.5',
        'tif': 'gtc',
        'price': '2110',
        'reduce_only': True,
    }


END = 1_800_000_000_000
TIME_FIELDS: Row = {
    'create_time': '1799999999.123456',
    'finish_time': 1799999999.456,
    'status': 'finished',
    'user': 'hidden',
}
COIN = '--venue gate --product coin_perpetual '


@pytest.fixture
def history_api(api: Wire, monkeypatch: pytest.MonkeyPatch) -> Wire:
    api.login()
    monkeypatch.setattr('votli.products.order_history.recent', lambda: (END - 604800000, END))
    return api


@pytest.mark.parametrize(
    ('prefix', 'symbol', 'asset'), [(PREFIX, SYMBOL, 'usdt'), (COIN, 'BTC_USD', 'btc')]
)
def test_finished_orders(
    history_api: Wire, capsys: pytest.CaptureFixture[str], prefix: str, symbol: str, asset: str
) -> None:
    order = ORDER | TIME_FIELDS | {'contract': symbol, 'size': '-2', 'left': '-1'}
    history_api.reply(
        [order | {'id': i} for i in range(300, 200, -1)],
        [order, order | {'id': 44, 'create_time': 1799000000}],
    )
    assert run(prefix + 'trade get-order-history --symbol ' + symbol, '') == 0
    result = json.loads(capsys.readouterr().out)
    assert result['settle'] == asset.upper()
    assert result['count'] == 101
    assert result['data'][0]['cTime'] == END - 877
    assert result['data'][0]['uTime'] == END - 544
    assert 'hidden' not in str(result)
    assert history_api.params(1)['offset'] == ['100']
    assert history_api.params(0)['contract'] == [symbol]
    for call in history_api.calls:
        assert urlsplit(call[1]).path == f'/api/v4/futures/{asset}/orders_timerange'
        verify_signature(call)


@pytest.mark.parametrize(
    ('prefix', 'symbol', 'asset'), [(PREFIX, SYMBOL, 'usdt'), (COIN, 'BTC_USD', 'btc')]
)
def test_finished_plans(
    history_api: Wire, capsys: pytest.CaptureFixture[str], prefix: str, symbol: str, asset: str
) -> None:
    strategy = PLAN | TIME_FIELDS | {'initial': {'contract': symbol}, 'trade_id': 12345}
    trail = TIME_FIELDS | {
        'id': 123,
        'settle': asset,
        'contract': symbol,
        'suborder_id': '9007199254740993',
        'created_at_precise': '1799999999.123654',
    }
    history_api.reply([strategy], {'code': 0, 'data': {'orders': [trail]}})
    assert run(prefix + 'trade get-algo-order-history --symbol ' + symbol, '') == 0
    result = json.loads(capsys.readouterr().out)
    assert result['count'] == 2
    for entry, key in zip(result['data'], ('12345', '9007199254740993'), strict=True):
        assert entry['algoId'] == '123'
        assert entry['orderLookups'] == [
            'vt ' + prefix + 'trade get-order --symbol ' + symbol + ' --order-id ' + key
        ]
    assert history_api.params(0)['status'] == ['finished']
    assert history_api.params(1)['is_finished'] == ['true']
    assert history_api.params(1)['page_num'] == ['1']
    assert 'hidden' not in str(result)


@pytest.mark.parametrize(
    'action', ['trade get-fill-history', 'account get-position-history', 'account get-bills']
)
def test_btc_archives(history_api: Wire, capsys: pytest.CaptureFixture[str], action: str) -> None:
    history_api.reply([{'contract': 'BTC_USD', 'id': 91, 'settle': 'btc'}])
    assert run(COIN + action + ' --symbol BTC_USD', '') == 0
    result = json.loads(capsys.readouterr().out)
    assert result['count'] == 1
    assert result['settle'] == 'BTC'
    assert '/futures/btc/' in history_api.calls[0][1]


@pytest.mark.parametrize(
    'change',
    [
        {'settle': 'btc'},
        {'contract': 'BTC_USD'},
        {'create_time': 'bad'},
        {'finish_time': 1},
        {'finish_time': '1799999999.123455'},
        {'id_string': '1234'},
    ],
)
def test_bad_history(history_api: Wire, change: Row) -> None:
    history_api.reply([ORDER | TIME_FIELDS | change])
    assert run(PREFIX + 'trade get-order-history' + SUFFIX + ' --export-dir .', '') == 1
    assert not list(Path('.').glob('vt-*.json'))


def test_history_repeated_keys(history_api: Wire) -> None:
    history_api.reply([ORDER | TIME_FIELDS] * 2, [ORDER] * 2)
    for kind in ('order', 'fill'):
        assert run(PREFIX + 'trade get-' + kind + '-history' + SUFFIX, '') == 1


def test_gate_strategy_pagination(history_api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    plan = PLAN | TIME_FIELDS
    trail = TIME_FIELDS | {'contract': SYMBOL, 'settle': 'usdt'}
    history_api.reply(
        [plan | {'id': i, 'id_string': str(i)} for i in range(100, 200)],
        [],
        {'code': 0, 'data': {'orders': [trail | {'id': str(i)} for i in range(100, 200)]}},
        {'code': 0, 'data': {'orders': [trail | {'id': '201'}]}},
    )
    assert run(PREFIX + 'trade get-algo-order-history' + SUFFIX, '') == 0
    assert json.loads(capsys.readouterr().out)['count'] == 201
    assert history_api.params(1)['offset'] == ['100']
    assert history_api.params(3)['page_num'] == ['2']
    assert not history_api.queue
