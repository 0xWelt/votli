"""Binance native spot lists, including deferred sizes and ambiguous results."""

import asyncio
import json
import sys
from types import SimpleNamespace
from typing import TYPE_CHECKING

import pytest

from votli import create_exchange
from votli.exchanges.binance import spot_lists

from tests.fixtures import spot as fx
from tests.helpers import SPOT_ADAPTERS, run
from tests.rest_helpers import Wire


if TYPE_CHECKING:
    from votli.core.values import Row


V = 'binance'
SPEC = fx.SPECS[V] | {
    'otoAllowed': True,
    'ocoAllowed': True,
    'opoAllowed': True,
    'orderTypes': ['LIMIT', 'LIMIT_MAKER', 'MARKET', 'STOP_LOSS_LIMIT', 'TAKE_PROFIT'],
}
CMD = fx.place(V) + ' --sl 90 --sl-limit 89'
CLIENT = fx.NATIVE[V]


@pytest.fixture
def api(monkeypatch: pytest.MonkeyPatch) -> Wire:
    seq = iter(('list1', 'tp1', 'sl1'))
    monkeypatch.setattr(SPOT_ADAPTERS[V], 'new_id', staticmethod(lambda: CLIENT))
    monkeypatch.setattr(spot_lists, 'uuid4', lambda: SimpleNamespace(hex=next(seq)))
    return Wire(monkeypatch, V, fx.ORIGINS[V])


def response(*, buy: bool = True, both: bool = True) -> dict[str, object]:
    symbol = fx.SYMBOLS[V]
    side, exit_side = ('BUY', 'SELL') if buy else ('SELL', 'BUY')
    entry: Row = {'clientOrderId': CLIENT, 'orderId': 123, 'symbol': symbol}
    loss: Row = {'clientOrderId': 'sl1' if both else 'tp1', 'orderId': 124, 'symbol': symbol}
    profit: Row = {'clientOrderId': 'tp1', 'orderId': 125, 'symbol': symbol}
    pending: Row = {'orderListId': 0, 'status': 'PENDING_NEW', 'side': exit_side}
    if not buy:
        pending['origQty'] = '0.5'
    orders = [loss, entry]
    reports = [
        entry
        | {
            'orderListId': 0,
            'status': 'NEW',
            'type': 'LIMIT_MAKER',
            'side': side,
            'price': '100.0',
            'origQty': '0.5',
        },
        loss
        | pending
        | {
            'type': 'STOP_LOSS_LIMIT',
            'timeInForce': 'GTC',
            'stopPrice': '90' if buy else '110',
            'price': '89' if buy else '111',
        },
    ]
    if both:
        orders.append(profit)
        reports.insert(
            0, profit | pending | {'type': 'TAKE_PROFIT', 'stopPrice': '110' if buy else '90'}
        )
    return {
        'symbol': symbol,
        'orderListId': 0,
        'listClientOrderId': 'list1',
        'listStatusType': 'EXEC_STARTED',
        'listOrderStatus': 'EXECUTING',
        'contingencyType': 'OTO',
        'orders': orders,
        'orderReports': reports,
    }


@pytest.mark.parametrize(
    ('buy', 'both', 'method'),
    [(True, False, 'opo'), (True, True, 'opoco'), (False, False, 'oto'), (False, True, 'otoco')],
)
def test_list_placement(
    api: Wire, buy: bool, both: bool, method: str, capsys: pytest.CaptureFixture[str]
) -> None:
    cmd = CMD if buy else fx.place(V).replace('side buy', 'side sell') + ' --sl 110 --sl-limit 111'
    if both:
        cmd += ' --tp 110' if buy else ' --tp 90'
    api.login()
    api.reply(fx.catalog(V, SPEC), response(buy=buy, both=both))
    assert run(cmd + ' --post-only') == 0
    result = json.loads(capsys.readouterr().out)
    assert result['groupId'] == '0'
    assert result['ordId'] == '123'
    assert result['protectionVerified'] is False
    assert result['events'][0]['exitSize'] == ('net_received' if buy else 'same_base_quantity')
    assert result['events'][0]['orderList'] == method.upper()
    assert result['events'][0]['groupLookup'].endswith('--algo-client-id list1')
    assert len(result['groupOrderIds']) == (3 if both else 2)
    assert result['lookup'].endswith('--order-id 123')
    assert [call[0] for call in api.calls] == ['GET', 'POST']
    assert api.calls[-1][1].split('?')[0].endswith('/api/v3/orderList/' + method)
    payload = {k: v[0] for k, v in api.params().items() if k not in ('signature', 'timestamp')}
    assert result['events'][0]['order'] == payload
    assert payload['workingType'] == 'LIMIT_MAKER'
    assert 'workingTimeInForce' not in payload
    key = 'pending' if not both else 'pendingBelow' if buy else 'pendingAbove'
    assert payload[key + 'Type'] == 'STOP_LOSS_LIMIT'
    assert payload[key + 'TimeInForce'] == 'GTC'
    assert payload[key + 'Price'] == ('89' if buy else '111')
    if both:
        assert payload['pendingAboveType' if buy else 'pendingBelowType'] == 'TAKE_PROFIT'
    if buy:
        assert 'pendingQuantity' not in payload
    else:
        assert payload['pendingQuantity'] == payload['workingQuantity'] == '0.5'


@pytest.mark.parametrize('flag', ['otoAllowed', 'opoAllowed', 'ocoAllowed', 'orderTypes'])
def test_missing_list_rule(api: Wire, flag: str) -> None:
    api.reply(fx.catalog(V, SPEC | {flag: ['LIMIT'] if flag == 'orderTypes' else False}))
    assert run(CMD + ' --tp 110') == 3
    assert len(api.calls) == 1


@pytest.mark.parametrize(
    'case', ['symbol', 'client', 'incomplete', 'duplicate', 'changed', 'timeout', 'status']
)
def test_unconfirmed(api: Wire, case: str, capsys: pytest.CaptureFixture[str]) -> None:
    reply = response()
    items = reply['orderReports']
    assert isinstance(items, list)
    if case == 'symbol':
        reply['symbol'] = 'ETHUSDT'
    if case == 'client':
        reply['listClientOrderId'] = 'other'
    if case == 'incomplete':
        items.pop()
    if case == 'duplicate':
        items[1] = items[0]
    if case == 'changed':
        items[-1]['stopPrice'] = '92'
    if case == 'status':
        items[-1]['status'] = 'REJECTED'
    api.login()
    api.reply(fx.catalog(V, SPEC), TimeoutError() if case == 'timeout' else reply)
    assert run(CMD + ' --post-only --tp 110') == 6
    result = json.loads(capsys.readouterr().out)
    assert result['lookup'].endswith('--client-id ' + CLIENT)
    assert len(api.calls) == 2


def test_no_individual_list_cancel(api: Wire) -> None:
    api.login()
    api.reply(fx.product(V), fx.record(V) | {'orderListId': 0})
    assert run(fx.prefix(V) + 'trade cancel-order --symbol BTCUSDT --order-ids 123') == 3
    assert [call[0] for call in api.calls] == ['GET', 'GET']


def test_full_fill_activation_and_readback(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    assert run(CMD, '') == 0
    plan = json.loads(capsys.readouterr().out)
    assert plan['order']['workingTimeInForce'] == 'GTC'
    assert 'full fill' in plan['warning']
    assert not api.calls
    api.login()
    item = fx.record(V) | {
        'orderListId': 0,
        'type': 'STOP_LOSS_LIMIT',
        'stopPrice': '90',
        'status': 'PENDING_NEW',
    }
    item.pop('origQty')
    api.reply(item)
    assert run(fx.prefix(V) + 'trade get-order --symbol BTCUSDT --order-id 123', '') == 0
    current = json.loads(capsys.readouterr().out)['data'][0]
    assert current['state'] == 'pending'
    assert current['stopPrice'] == '90'
    assert 'sz' not in current


EXIT = fx.prefix(V) + 'trade place-algo-order --symbol BTCUSDT --unit base --quantity 0.5 --side '


@pytest.mark.parametrize('buy', [True, False])
@pytest.mark.parametrize('case', ['one', 'pair', 'wrong', 'timeout'])
def test_independent_exits(
    api: Wire, buy: bool, case: str, capsys: pytest.CaptureFixture[str]
) -> None:
    market = fx.catalog(V, SPEC)
    side = 'buy' if buy else 'sell'
    profit, loss, limit = ('90', '110', '111') if buy else ('110', '90', '89')
    cmd = EXIT + side + f' --tp {profit}'
    base = {'symbol': 'BTCUSDT', 'side': side.upper(), 'origQty': '0.5', 'status': 'NEW'}
    tp = base | {
        'orderId': 123,
        'type': 'TAKE_PROFIT',
        'stopPrice': profit,
        'clientOrderId': CLIENT,
    }
    sl = base | {
        'orderId': 124,
        'type': 'STOP_LOSS_LIMIT',
        'stopPrice': loss,
        'price': limit,
        'timeInForce': 'GTC',
        'clientOrderId': 'tp1',
    }
    reply: object = tp | {'orderListId': -1}
    if case != 'one':
        cmd += f' --sl {loss} --sl-limit {limit}'
        reply = {
            'orderListId': 21,
            'listClientOrderId': 'list1',
            'listStatusType': 'EXEC_STARTED',
            'listOrderStatus': 'EXECUTING',
            'symbol': 'BTCUSDT',
            'contingencyType': 'OCO',
            'orders': [tp, sl],
            'orderReports': [
                sl | {'orderListId': 21},
                tp | {'orderListId': 99 if case == 'wrong' else 21},
            ],
        }
    api.login()
    api.reply(market, fx.tick(V), TimeoutError() if case == 'timeout' else reply)
    assert run(cmd) == (6 if case in ('wrong', 'timeout') else 0)
    out = json.loads(capsys.readouterr().out)
    assert [c[0] for c in api.calls] == ['GET', 'GET', 'POST']
    params = api.params()
    assert params['quantity'] == ['0.5']
    assert params['side'] == [side.upper()]
    assert out['protectionVerified'] is False
    if case == 'one':
        assert out['ordId'] == '123'
        assert params['stopPrice'] == [profit]
        assert 'price' not in params
    else:
        assert '/orderList/oco?' in api.calls[-1][1]
        assert params['belowType' if buy else 'aboveType'] == ['TAKE_PROFIT']
        assert params['abovePrice' if buy else 'belowPrice'] == [limit]
        assert params['aboveStopPrice' if buy else 'belowStopPrice'] == [loss]
        if case == 'pair':
            assert out['groupId'] == '21'
            assert out['groupOrderIds'] == ['123', '124']
            assert out['ordId'] is None
            assert len(out['groupLookups']) == 2
        else:
            assert out['lookup'].endswith('--client-id ' + CLIENT)


def test_oco_rules(api: Wire) -> None:
    cmd = EXIT + 'sell --tp 110 --tp-limit 99 --sl 90 --sl-limit 89'
    enabled = SPEC | {'orderTypes': ['LIMIT', 'STOP_LOSS_LIMIT', 'TAKE_PROFIT_LIMIT']}
    api.reply(
        fx.catalog(V, enabled | {'ocoAllowed': False}),
        fx.catalog(V, SPEC),
        fx.catalog(V, enabled),
        fx.tick(V),
    )
    assert run(cmd) == 3
    assert run(cmd) == 3
    assert run(cmd) == 1
    assert all(c[0] == 'GET' for c in api.calls)


LIST = response() | {'transactionTime': 1777777777777}
SELECTOR = ' --symbol ' + fx.SYMBOLS[V] + ' --algo-type order_list'
TRADE = '--venue binance --product spot trade '
DETAIL = TRADE + 'get-algo-order' + SELECTOR


@pytest.mark.parametrize(
    ('flag', 'param', 'value'),
    [('algo-id', 'orderListId', '0'), ('algo-client-id', 'origClientOrderId', 'list1')],
)
def test_list_detail(
    api: Wire, capsys: pytest.CaptureFixture[str], flag: str, param: str, value: str
) -> None:
    api.login()
    api.reply(LIST)
    assert run(DETAIL + f' --{flag} {value}', '') == 0
    data = json.loads(capsys.readouterr().out)['data'][0]
    assert api.calls[0][0] == 'GET'
    assert api.calls[0][1].split('?')[0].endswith('/api/v3/orderList')
    assert api.params()[param] == [value]
    assert set(api.params()) == {'timestamp', 'signature', param}
    assert data['algoId'] == '0'
    assert data['algoClOrdId'] == 'list1'
    assert data['state'] == 'live'
    assert len(data['orders']) == 3
    assert {'ordId': '123', 'clOrdId': CLIENT} in data['orders']
    assert 'orderReports' not in data


def test_closed_list(api: Wire, monkeypatch: pytest.MonkeyPatch) -> None:
    for stream in (sys.stdout, sys.stderr):
        monkeypatch.setattr(stream, 'isatty', lambda: True)
    api.login()
    api.reply(LIST | {'listStatusType': 'ALL_DONE', 'listOrderStatus': 'ALL_DONE'})

    async def check() -> None:
        async with create_exchange(V, product='spot') as session:
            res = await session.trade.get_algo_order(
                symbol=fx.SYMBOLS[V], algo_type='order_list', algo_id='0'
            )
            assert res.final['algoType'] == 'order_list'
            assert res.code == 0

    asyncio.run(check())


@pytest.mark.parametrize(
    'change',
    [
        {'orderListId': True},
        {'orderListId': 1},
        {'symbol': 'OTHER'},
        {'transactionTime': 0},
        {'listStatusType': 'ALL_DONE'},
        {'contingencyType': 'OCO'},
        {'orders': [{'symbol': fx.SYMBOLS[V], 'orderId': 12, 'clientOrderId': 'abc'}] * 2},
        {'orders': [{'symbol': 'OTHER', 'orderId': 12, 'clientOrderId': 'abc'}] * 2},
    ],
)
def test_bad_list(api: Wire, change: Row) -> None:
    api.login()
    api.reply(LIST | change)
    assert run(DETAIL + ' --algo-id 0', '') == 1
    assert len(api.calls) == 1


def test_list_client_reference(api: Wire) -> None:
    api.login()
    api.reply(LIST)
    assert run(DETAIL + ' --algo-client-id other', '') == 1


@pytest.mark.parametrize(
    'ref',
    ['', ' --algo-id 01', ' --algo-id 9223372036854775808', ' --algo-id 0 --algo-client-id list1'],
)
def test_bad_list_selector(api: Wire, ref: str) -> None:
    with pytest.raises(SystemExit) as exc:
        run(DETAIL + ref, '')
    assert exc.value.code == 2
    assert not api.calls


OPEN = TRADE + 'get-open-algo-orders' + SELECTOR


def test_open_list_scope(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    api.login()
    other = LIST | {'symbol': 'ETHUSDT'}
    api.reply([other, LIST], [other])
    assert run(OPEN + ' --limit 1', '') == 0
    result = json.loads(capsys.readouterr().out)
    assert result['data'][0]['algoId'] == '0'
    assert result['possiblyTruncated']
    assert api.calls[0][1].split('?')[0].endswith('/api/v3/openOrderList')
    assert set(api.params()) == {'timestamp', 'signature'}
    assert run(OPEN, '') == 0
    assert json.loads(capsys.readouterr().out)['data'] == []


def test_open_list_consistency(api: Wire) -> None:
    api.login()
    done = LIST | {'listStatusType': 'ALL_DONE', 'listOrderStatus': 'ALL_DONE', 'orderListId': 1}
    api.reply([LIST, done], [LIST, LIST], [{}])
    for _ in range(3):
        assert run(OPEN + ' --limit 1', '') == 1
    assert len(api.calls) == 3


def test_open_lists_python(api: Wire, monkeypatch: pytest.MonkeyPatch) -> None:
    for stream in (sys.stdout, sys.stderr):
        monkeypatch.setattr(stream, 'isatty', lambda: True)
    api.login()
    api.reply([LIST | {'listStatusType': 'UPDATED'}])

    async def check() -> None:
        async with create_exchange(V, product='spot') as session:
            result = await session.trade.get_open_algo_orders(
                symbol=fx.SYMBOLS[V], algo_type='order_list'
            )
            assert result.final['algoType'] == 'order_list'
            assert result.final['possiblyTruncated'] is False

    asyncio.run(check())


HISTORY = TRADE + 'get-algo-order-history --symbol ' + fx.SYMBOLS[V]
TIME = 1777777777777
WINDOW = f' --start-time {TIME} --end-time {TIME + 86400000}'


def test_history_scope(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    api.login()
    other = LIST | {'symbol': 'OTHER', 'orderListId': 1}
    done = LIST | {'listStatusType': 'ALL_DONE', 'listOrderStatus': 'ALL_DONE'}
    api.reply([other, done], [other])
    assert run(HISTORY + WINDOW + ' --limit 2', '') == 0
    result = json.loads(capsys.readouterr().out)
    assert api.calls[-1][1].split('?')[0].endswith('/api/v3/allOrderList')
    assert api.params()['startTime'] == [str(TIME)]
    assert api.params()['endTime'] == [str(TIME + 86400000 - 1)]
    assert 'symbol' not in api.params()
    assert result['windowField'] == 'transactionTime'
    assert result['accountCount'] == 2
    assert result['count'] == 1
    assert result['data'][0]['state'] == 'finished'
    assert run(HISTORY + ' --from-id 0 --limit 1', '') == 0
    page = json.loads(capsys.readouterr().out)
    assert api.params()['fromId'] == ['0']
    assert 'startTime' not in api.params()
    assert page['possiblyTruncated']
    assert page['data'] == []


def test_history_python(api: Wire, monkeypatch: pytest.MonkeyPatch) -> None:
    for stream in (sys.stdout, sys.stderr):
        monkeypatch.setattr(stream, 'isatty', lambda: True)
    api.login()
    api.reply([])

    async def check() -> None:
        async with create_exchange(V, product='spot') as session:
            res = await session.trade.get_algo_order_history(symbol=fx.SYMBOLS[V])
            assert res.final['count'] == 0
            assert res.final['accountWindow'] == 500

    asyncio.run(check())


@pytest.mark.parametrize(
    'extra',
    [
        WINDOW + ' --from-id 0',
        f' --start-time {TIME}',
        f' --end-time {TIME}',
        ' --from-id -1',
        f' --start-time {TIME} --end-time {TIME + 86400001}',
        ' --limit 1001',
    ],
)
def test_invalid_history_range(api: Wire, extra: str) -> None:
    with pytest.raises(SystemExit) as exc:
        run(HISTORY + extra, '')
    assert exc.value.code == 2
    assert not api.calls


@pytest.mark.parametrize(
    ('extra', 'page'),
    [
        (' --from-id 1', [LIST]),
        (' --limit 1', [LIST, LIST]),
        ('', [LIST, LIST]),
        (WINDOW, [LIST | {'transactionTime': TIME + 86400000}]),
        (WINDOW, [LIST | {'transactionTime': TIME - 1}]),
    ],
)
def test_inconsistent_list_history(api: Wire, extra: str, page: list[object]) -> None:
    api.login()
    api.reply(page)
    assert run(HISTORY + extra, '') == 1
    assert len(api.calls) == 1


CANCEL = TRADE + 'cancel-algo-order' + SELECTOR + ' --algo-id 0'


def members() -> list[Row]:
    refs = LIST['orders']
    assert isinstance(refs, list)
    return [
        entry
        | {
            'orderListId': 0,
            'status': 'NEW' if entry['orderId'] == 123 else 'PENDING_NEW',
            'side': 'BUY' if entry['orderId'] == 123 else 'SELL',
            'origQty': '0.5',
            'executedQty': '0',
        }
        for entry in refs
    ]


def canceled(orders: list[Row]) -> Row:
    return LIST | {
        'listOrderStatus': 'ALL_DONE',
        'listStatusType': 'ALL_DONE',
        'orderReports': [
            v
            | {
                'status': 'CANCELED',
                'origClientOrderId': v['clientOrderId'],
                'clientOrderId': 'cancel',
            }
            for v in reversed(orders)
            if v['status'] != 'FILLED'
        ],
    }


@pytest.mark.parametrize('activated', [True, False])
def test_cancel_whole_list(
    api: Wire, capsys: pytest.CaptureFixture[str], *, activated: bool
) -> None:
    api.login()
    group = members()
    if activated:
        for item in group:
            item['status'] = 'NEW'
        group[1].update(status='FILLED', executedQty='0.5')
    api.reply(fx.catalog(V, SPEC), LIST, *group, canceled(group))
    assert run(CANCEL) == 0
    result = json.loads(capsys.readouterr().out)
    assert result['groupId'] == '0'
    assert set(result['groupOrderIds']) == ({'124', '125'} if activated else {'123', '124', '125'})
    assert len(result['groupLookups']) == len(result['groupOrderIds'])
    assert len(result['events'][0]['current']['orders']) == 3
    assert [call[0] for call in api.calls] == ['GET'] * 5 + ['DELETE']
    assert api.calls[-1][1].split('?')[0].endswith('/api/v3/orderList')
    assert api.params()['symbol'] == [fx.SYMBOLS[V]]
    assert api.params()['orderListId'] == ['0']
    assert api.params()['listClientOrderId'] == ['list1']


def test_list_cancel_preview(api: Wire) -> None:
    assert run(CANCEL, '') == 0
    assert not api.calls
    api.reply(fx.catalog(V, SPEC))
    assert run(CANCEL, '--check') == 0
    assert len(api.calls) == 1


@pytest.mark.parametrize(
    'change',
    [
        {'orderListId': 1},
        {'orderId': 111},
        {'clientOrderId': 'bad'},
        {'status': 'PENDING_CANCEL'},
        {'executedQty': '0.3'},
        {'side': 'UNKNOWN'},
    ],
)
def test_no_delete_for_unknown_member(api: Wire, change: Row) -> None:
    api.login()
    api.reply(fx.catalog(V, SPEC), LIST, members()[0] | change)
    assert run(CANCEL) == 1
    assert [call[0] for call in api.calls] == ['GET'] * 3


@pytest.mark.parametrize(
    'problem', ['missing', 'duplicate', 'client', 'partial', 'filled', 'wrong_list', 'timeout']
)
def test_uncertain_list_cancellation(
    api: Wire, capsys: pytest.CaptureFixture[str], problem: str
) -> None:
    api.login()
    group = members()
    reply = canceled(group)
    reports = reply['orderReports']
    assert isinstance(reports, list)
    if problem == 'missing':
        reports.pop()
    elif problem == 'duplicate':
        reports[0] = reports[1]
    elif problem == 'client':
        reports[0]['origClientOrderId'] = 'wrong'
    elif problem == 'partial':
        reports[0]['executedQty'] = '0.2'
    elif problem == 'filled':
        reports[0]['status'] = 'FILLED'
    elif problem == 'wrong_list':
        reply['orderListId'] = 2
    api.reply(fx.catalog(V, SPEC), LIST, *group, TimeoutError() if problem == 'timeout' else reply)
    assert run(CANCEL) == 6
    result = json.loads(capsys.readouterr().out)
    assert result['status'] == 'unknown'
    assert result['lookup'].endswith('--algo-id 0')
    assert len([c for c in api.calls if c[0] == 'DELETE']) == 1


def test_cancel_list_python_preview(api: Wire) -> None:
    async def preview() -> None:
        async with create_exchange(V, product='spot') as client:
            result = await client.trade.cancel_algo_order(
                symbol=fx.SYMBOLS[V], algo_type='order_list', algo_id='0'
            )
            assert result.final['status'] == 'preview'
            assert result.final['algoId'] == '0'

    asyncio.run(preview())
    assert not api.calls


def iceberg_spec(limit: int = 5, *, allowed: bool = True) -> object:
    filters = SPEC['filters']
    assert isinstance(filters, list)
    return fx.catalog(
        V,
        SPEC
        | {
            'icebergAllowed': allowed,
            'filters': [*filters, {'filterType': 'ICEBERG_PARTS', 'limit': limit}],
        },
    )


DISPLAY = fx.place(V) + ' --display-quantity 0.1'


@pytest.mark.parametrize(('shown', 'code'), [('0.1', 0), ('0.2', 6), (None, 6)])
def test_display(
    api: Wire, capsys: pytest.CaptureFixture[str], shown: str | None, code: int
) -> None:
    api.login()
    assert run(DISPLAY, '') == 0
    assert json.loads(capsys.readouterr().out)['order']['icebergQty'] == '0.1'
    assert not api.calls
    api.reply(iceberg_spec(), fx.record(V) | {'icebergQty': shown})
    assert run(DISPLAY) == code
    assert api.params()['icebergQty'] == ['0.1']
    assert api.params()['quantity'] == ['0.5']
    assert len(api.calls) == 2


def test_visible_entry_only(api: Wire) -> None:
    api.login()
    reply = response(both=False)
    reports = reply['orderReports']
    assert isinstance(reports, list)
    for record in reports:
        if record['clientOrderId'] == CLIENT:
            record['icebergQty'] = '0.1'
    api.reply(iceberg_spec(), reply)
    assert run(CMD + ' --post-only --display-quantity 0.1') == 0
    assert api.params()['workingIcebergQty'] == ['0.1']
    assert not any('Iceberg' in k and k.startswith('pending') for k in api.params())


def test_display_guards(api: Wire) -> None:
    assert run(DISPLAY + ' --time-in-force ioc', '') == 3
    for qty in ('0', '0.5', '0.6'):
        with pytest.raises(SystemExit) as err:
            run(fx.place(V) + ' --display-quantity ' + qty, '')
        assert err.value.code == 2
    assert not api.calls
    api.reply(iceberg_spec(allowed=False), iceberg_spec(4), iceberg_spec())
    assert run(DISPLAY, '--check') == 3
    assert run(DISPLAY, '--check') == 1
    assert run(DISPLAY + '005', '--check') == 1
    assert all(call[0] == 'GET' for call in api.calls)


def test_display_precheck(api: Wire) -> None:
    api.login()
    api.reply(iceberg_spec(), {})
    assert run(DISPLAY, '--precheck') == 0
    assert api.calls[-1][1].split('?')[0].endswith('/order/test')
    assert api.params()['icebergQty'] == ['0.1']
