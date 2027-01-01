"""Cash protection stays on the native order request, even on ambiguous responses."""

import json
from typing import TYPE_CHECKING

import pytest

from votli import SPOT_VENUES
from votli.core import transport

from tests import spot_fixtures as fx
from tests.helpers import run
from tests.rest_helpers import Wire


if TYPE_CHECKING:
    from unittest.mock import Mock


def exchange(v: str, monkeypatch: pytest.MonkeyPatch) -> Wire:
    monkeypatch.setattr(SPOT_VENUES[v], 'new_id', staticmethod(lambda: fx.NATIVE[v]))
    return Wire(monkeypatch, v, fx.ORIGINS[v])


@pytest.fixture(params=['okx', 'bybit'])
def api(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> Wire:
    return exchange(request.param, monkeypatch)


@pytest.mark.parametrize('case', ['accepted', 'timeout'])
@pytest.mark.parametrize('side', ['buy', 'sell'])
def test_native_children(
    api: Wire, side: str, case: str, capsys: pytest.CaptureFixture[str]
) -> None:
    v = api.venue
    tp, sl = ('110', '90') if side == 'buy' else ('90', '110')
    cmd = (
        fx.place(v).replace('side buy', 'side ' + side)
        + f' --tp {tp} --sl {sl} --sl-limit {sl} --tp-type last'
    )
    assert run(cmd, '') == 0
    preview = json.loads(capsys.readouterr().out)
    assert preview['protection'] == 'attached'
    assert not api.calls
    api.login()
    api.reply(fx.product(v), fx.ack(v) if case == 'accepted' else TimeoutError())
    assert run(cmd) == (0 if case == 'accepted' else 6)
    result = json.loads(capsys.readouterr().out)
    assert result['protectionVerified'] is False
    assert result['status'] == ('accepted' if case == 'accepted' else 'unknown')
    assert [c[0] for c in api.calls] == ['GET', 'POST']
    body = api.body()
    assert body == preview['order']
    if v == 'okx':
        assert body['attachAlgoOrds'] == [
            {
                'tpTriggerPx': tp,
                'tpTriggerPxType': 'last',
                'tpOrdPx': '-1',
                'slTriggerPx': sl,
                'slTriggerPxType': 'last',
                'slOrdPx': sl,
            }
        ]
    else:
        assert body['takeProfit'] == tp
        assert body['stopLoss'] == sl
        assert body['slLimitPrice'] == sl
        assert body['slOrderType'] == 'Limit'
        assert body['tpOrderType'] == 'Market'
        assert not {'tpLimitPrice', 'slTriggerBy', 'tpTriggerBy', 'tpslMode'} & body.keys()


@pytest.mark.parametrize(
    'args', ['--tp 90', '--sl 100', '--tp-limit 120', '--sl-type last', '--sl 0']
)
def test_invalid_legs(api: Wire, args: str) -> None:
    with pytest.raises(SystemExit):
        run(fx.place(api.venue) + ' ' + args)
    assert not api.calls


def test_no_substitution(api: Wire, wire: Mock) -> None:
    v = api.venue
    assert run(fx.place(v) + ' --tp 110 --tp-type mark') == 3
    assert run(fx.place(v).replace('limit', 'market').replace('--price 100', '--tp 110')) == 3
    assert not api.calls
    api.reply(fx.product(v))
    assert run(fx.place(v) + ' --sl 90 --sl-limit 89.001') == 1
    wire.credentials.assert_not_called()


@pytest.mark.parametrize(
    ('side', 'unit', 'leg'), [('sell', 'base', '--tp 95'), ('buy', 'quote', '--sl 95')]
)
def test_market_reference(
    side: str,
    unit: str,
    leg: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    api = exchange('okx', monkeypatch)
    cmd = (
        fx.prefix('okx')
        + f'trade place-order --symbol BTC-USDT --side {side} --order-type market --unit {unit} --quantity 5 {leg}'
    )
    api.reply(fx.product('okx'), fx.tick('okx'))
    assert run(cmd, '--check') == 0
    plan = json.loads(capsys.readouterr().out)
    assert plan['referenceLastPrice'] == '100'
    assert plan['order']['tgtCcy'] == unit + '_ccy'
    assert len(plan['order']['attachAlgoOrds'][0]) == 3
    api.reply(fx.product('okx'), fx.tick('okx'))
    assert run(cmd.replace('95', '105')) == 1
    assert all(call[0] == 'GET' for call in api.calls)


def test_parent_readback(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    v = api.venue
    api.login()
    item = fx.record(v)
    if v == 'okx':
        item.update(
            attachAlgoOrds=[{'tpTriggerPx': '108', 'failCode': '51000', 'secret': 'forbidden'}]
        )
    else:
        item.update(takeProfit='108', tpOrderType='Market', other='forbidden')
    api.reply(fx.listing(v, item, detail=True))
    assert run(fx.prefix(v) + f'trade get-order --symbol {fx.SYMBOLS[v]} --order-id 123', '') == 0
    output = capsys.readouterr().out
    assert 'forbidden' not in output
    record = json.loads(output)['data'][0]
    if v == 'okx':
        assert record['attachAlgoOrds'] == [{'tpTriggerPx': '108', 'failCode': '51000'}]
    else:
        assert record['takeProfit'] == '108'
        assert record['tpOrderType'] == 'Market'


def test_unsupported_attachment(monkeypatch: pytest.MonkeyPatch) -> None:
    api = exchange('binance', monkeypatch)
    assert (
        run(
            fx.place('binance').replace('limit --side buy --price 100', 'market --side buy')
            + ' --sl 90'
        )
        == 3
    )
    assert not api.calls


@pytest.mark.parametrize('venue', ['gate', 'bitget'])
def test_explicit_execution_limits(
    venue: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    api = exchange(venue, monkeypatch)
    cmd = fx.place(venue) + ' --tp 110 --sl 90 --tp-limit 109'
    assert run(cmd) == 3
    assert not api.calls
    capsys.readouterr()
    api.login()
    api.reply(fx.product(venue), fx.ack(venue))
    assert run(cmd + ' --sl-limit 89') == 0
    result = json.loads(capsys.readouterr().out)
    assert result['protectionVerified'] is False
    assert [call[0] for call in api.calls] == ['GET', 'POST']
    order = api.body()
    assert order == result['events'][0]['order']
    if venue == 'gate':
        assert order['stop_profit'] == {'trigger_price': '110', 'order_price': '109'}
        assert order['stop_loss'] == {'trigger_price': '90', 'order_price': '89'}
        detail = {
            'stop_profit': {'trigger_price': '110', 'order_price': '109', 'secret': 'forbidden'}
        }
    else:
        assert order['presetTakeProfitPrice'] == '110'
        assert order['executeTakeProfitPrice'] == '109'
        assert order['presetStopLossPrice'] == '90'
        assert order['executeStopLossPrice'] == '89'
        detail = {'presetTakeProfitPrice': '110', 'executeTakeProfitPrice': '109'}
    api.reply(fx.listing(venue, fx.record(venue) | detail, detail=True))
    assert (
        run(fx.prefix(venue) + f'trade get-order --symbol {fx.SYMBOLS[venue]} --order-id 123', '')
        == 0
    )
    report = capsys.readouterr().out
    assert 'forbidden' not in report
    current = json.loads(report)['data'][0]
    for key in detail:
        assert current[key] == order[key]


@pytest.mark.parametrize('venue', ['gate', 'bitget'])
def test_limit_exit_on_market_parent(
    venue: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    api = exchange(venue, monkeypatch)
    cmd = (
        fx.prefix(venue)
        + f'trade place-order --symbol {fx.SYMBOLS[venue]} --side sell --order-type market --unit base --quantity 1 --sl 105 --sl-limit 106'
    )
    if venue == 'gate':
        assert run(cmd) == 3
        assert not api.calls
        return
    api.reply(fx.product(venue), fx.tick(venue))
    assert run(cmd, '--check') == 0
    order = json.loads(capsys.readouterr().out)['order']
    assert order['executeStopLossPrice'] == '106'
    assert 'price' not in order
    assert 'presetTakeProfitPrice' not in order


OK_EXIT = (
    fx.prefix('okx') + 'trade place-algo-order --unit base --quantity 1 --symbol BTC-USDT --side '
)
OK_OPEN = fx.prefix('okx') + 'trade get-open-algo-orders --symbol BTC-USDT --algo-type oco'
OK_CANCEL = (
    fx.prefix('okx') + 'trade cancel-algo-order --symbol BTC-USDT --algo-type oco --algo-id 77'
)
OK_ALGO: dict[str, object] = {
    'instId': 'BTC-USDT',
    'instType': 'SPOT',
    'tdMode': 'cash',
    'side': 'sell',
    'sz': '1',
    'ordType': 'oco',
    'algoId': '77',
    'algoClOrdId': fx.CLIENT,
    'state': 'live',
    'sensitive': 'redacted',
    'tpTriggerPx': '110',
    'tpOrdPx': '-1',
    'slTriggerPx': '90',
    'slOrdPx': '-1',
}


@pytest.mark.parametrize(
    ('args', 'kind'),
    [
        ('sell --tp 110 --sl 90 --sl-limit 89', 'oco'),
        ('buy --sl 110 --sl-limit 111 --tp 90 --tp-limit 89', 'oco'),
        ('buy --sl 110', 'conditional'),
        ('sell --tp 110', 'conditional'),
    ],
)
@pytest.mark.parametrize('case', ['accepted', 'other', 'timeout'])
def test_okx_cash_strategy(
    monkeypatch: pytest.MonkeyPatch,
    args: str,
    kind: str,
    case: str,
    capsys: pytest.CaptureFixture[str],
) -> None:
    api = exchange('okx', monkeypatch)
    api.login()
    api.reply(
        fx.product('okx'),
        fx.tick('okx'),
        TimeoutError()
        if case == 'timeout'
        else fx.okx(
            {
                'sCode': '0',
                'algoId': '77',
                'algoClOrdId': fx.CLIENT if case == 'accepted' else 'other',
            }
        ),
    )
    assert run(OK_EXIT + args) == (0 if case == 'accepted' else 6)
    result = json.loads(capsys.readouterr().out)
    assert result['algoType'] == kind
    assert result['protectionVerified'] is False
    assert api.calls[-1][1].endswith('/trade/order-algo')
    assert [c[0] for c in api.calls] == ['GET', 'GET', 'POST']
    payload = api.body()
    assert payload['tdMode'] == 'cash'
    assert payload['ordType'] == kind
    assert payload['sz'] == '1'
    assert payload['algoClOrdId'] == fx.CLIENT
    if args == 'buy --sl 110':
        assert payload['tgtCcy'] == 'base_ccy'
    else:
        assert 'tgtCcy' not in payload
    assert ('tpTriggerPx' in payload) == ('--tp ' in args)
    assert ('slTriggerPx' in payload) == ('--sl ' in args)
    row = OK_ALGO | payload
    api.reply(fx.okx(row))
    assert run(result['lookup'].removeprefix('vt '), '') == 0
    out = capsys.readouterr().out
    assert 'redacted' not in out
    item = json.loads(out)['data'][0]
    assert item['algoId'] == '77'
    assert item['quantityUnit'] == 'base'
    assert api.params() == (
        {'algoId': ['77']} if case == 'accepted' else {'algoClOrdId': [fx.CLIENT]}
    )


def test_okx_oco_scope(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    api = exchange('okx', monkeypatch)
    assert run(OK_EXIT + 'buy --tp 90 --sl 110') == 3
    assert run(OK_EXIT + 'buy --tp 90 --tp-limit 90 --sl 110') == 3
    assert not api.calls
    capsys.readouterr()
    api.login()
    api.reply(fx.okx(OK_ALGO))
    assert run(OK_OPEN, '') == 0
    assert api.params()['ordType'] == ['oco']
    assert api.params()['instType'] == ['SPOT']
    for changes in (
        {'instType': 'SWAP'},
        {'tdMode': 'cross'},
        {'ordType': 'conditional'},
        {'state': 'effective'},
        {'algoId': '78'},
    ):
        api.reply(fx.product('okx'), fx.okx(OK_ALGO | changes))
        assert run(OK_CANCEL) == 1
    assert all(c[0] == 'GET' for c in api.calls)


@pytest.mark.parametrize(('oid', 'code'), [('77', 0), ('12', 6)])
def test_okx_oco_cancel(monkeypatch: pytest.MonkeyPatch, oid: str, code: int) -> None:
    api = exchange('okx', monkeypatch)
    api.login()
    api.reply(fx.product('okx'), fx.okx(OK_ALGO), fx.okx({'sCode': '0', 'algoId': oid}))
    assert run(OK_CANCEL) == code
    assert json.loads(api.calls[-1][3]) == [{'instId': 'BTC-USDT', 'algoId': '77'}]
    assert len(api.calls) == 3


BY_EXIT = (
    fx.prefix('bybit') + 'trade place-algo-order --symbol BTCUSDT --unit base --quantity 1 --side '
)
BY_OPEN = fx.prefix('bybit') + 'trade get-open-algo-orders --symbol BTCUSDT --algo-type tpslOrder'
BY_CANCEL = (
    fx.prefix('bybit')
    + 'trade cancel-algo-order --symbol BTCUSDT --algo-type tpslOrder --algo-id 123'
)
BY_STOP = fx.record('bybit') | {
    'triggerPrice': '90',
    'orderStatus': 'Untriggered',
    'stopOrderType': 'tpslOrder',
}


@pytest.mark.parametrize('timeout', [False, True])
@pytest.mark.parametrize('args', ['sell --sl 90 --sl-limit 89', 'buy --tp 90'])
def test_bybit_separate_cash_trigger(
    monkeypatch: pytest.MonkeyPatch, args: str, timeout: bool, capsys: pytest.CaptureFixture[str]
) -> None:
    api = exchange('bybit', monkeypatch)
    api.login()
    api.reply(fx.product('bybit'), fx.tick('bybit'), TimeoutError() if timeout else fx.ack('bybit'))
    assert run(BY_EXIT + args) == (6 if timeout else 0)
    result = json.loads(capsys.readouterr().out)
    assert result['algoType'] == 'tpslOrder'
    order = api.body()
    assert order['triggerPrice'] == '90'
    assert 'triggerDirection' not in order
    assert order['isLeverage'] == 0
    assert order['orderFilter'] == 'tpslOrder'
    if args.startswith('buy'):
        assert order['marketUnit'] == 'baseCoin'
        assert order['orderType'] == 'Market'
    else:
        assert order['price'] == '89'
        assert order['orderType'] == 'Limit'
    assert len(api.calls) == 3
    api.reply(fx.bypage(), fx.bypage(BY_STOP | order | {'isLeverage': '0'}))
    assert run(result['lookup'].removeprefix('vt '), '') == 0
    assert api.calls[-1][1].split('?')[0].endswith('/order/history')
    assert api.params()['orderFilter'] == ['tpslOrder']
    assert api.params()['orderLinkId' if timeout else 'orderId'] == (
        [fx.CLIENT] if timeout else ['123']
    )
    item = json.loads(capsys.readouterr().out)['data'][0]
    assert item['state'] == 'live'
    assert item['quantityUnit'] == 'base'


def test_bybit_trigger_scope(monkeypatch: pytest.MonkeyPatch) -> None:
    api = exchange('bybit', monkeypatch)
    api.login()
    api.reply(fx.bypage(BY_STOP))
    assert run(BY_OPEN, '') == 0
    assert api.params()['orderFilter'] == ['tpslOrder']
    for changes in (
        {'isLeverage': '1'},
        {'stopOrderType': 'StopOrder'},
        {'orderStatus': 'New'},
        {'orderId': '999'},
    ):
        api.reply(fx.product('bybit'), fx.bypage(BY_STOP | changes))
        assert run(BY_CANCEL) == 1
    assert all(c[0] == 'GET' for c in api.calls)
    api.reply(fx.product('bybit'), fx.bypage(BY_STOP), fx.ack('bybit', cancel=True))
    assert run(BY_CANCEL) == 0
    assert api.body() == {
        'category': 'spot',
        'symbol': 'BTCUSDT',
        'orderFilter': 'tpslOrder',
        'orderId': '123',
    }


GATE_EXIT = (
    fx.prefix('gate')
    + 'trade place-algo-order --symbol BTC_USDT --unit base --quantity 1 --side sell --sl 90 --sl-limit 89'
)
GATE_CANCEL = (
    fx.prefix('gate') + 'trade cancel-algo-order --symbol BTC_USDT --algo-type price --algo-id 77'
)
GATE_PRICE = {
    'market': 'BTC_USDT',
    'id': 77,
    'trigger': {'price': '90', 'rule': '<=', 'expiration': 3600},
    'put': {
        'price': '89',
        'amount': '1',
        'account': 'normal',
        'side': 'sell',
        'type': 'limit',
        'text': 'api',
    },
    'status': 'open',
    'user': 'sensitive',
}


@pytest.mark.parametrize('case', ['accepted', 'timeout', 'crossed'])
def test_gate_exit_refs(
    monkeypatch: pytest.MonkeyPatch, case: str, capsys: pytest.CaptureFixture[str]
) -> None:
    api = exchange('gate', monkeypatch)
    api.login()
    response = {'id': 77} if case == 'accepted' else {'id': 77, 'market': 'OTHER'}
    api.reply(
        fx.product('gate'),
        fx.tick('gate'),
        TimeoutError()
        if case == 'timeout'
        else transport.Response(201, json.dumps(response).encode()),
    )
    accepted = case == 'accepted'
    assert run(GATE_EXIT) == (0 if accepted else 6)
    output = json.loads(capsys.readouterr().out)
    assert output['algoClOrdId'] is None
    assert 'algoClOrdId' not in output['events'][0]
    assert len(api.calls) == 3
    assert api.calls[-1][1].endswith('/price_orders')
    body = json.loads(api.calls[-1][3])
    assert body['trigger'] == {'price': '90', 'rule': '<='}
    assert body['put']['account'] == 'normal'
    assert body['put']['price'] == '89'
    api.reply(GATE_PRICE if accepted else [GATE_PRICE])
    assert run(output['lookup'].removeprefix('vt '), '') == 0
    assert 'sensitive' not in capsys.readouterr().out
    if accepted:
        assert api.calls[-1][1].endswith('/price_orders/77')
    else:
        assert api.params()['account'] == ['normal']
        assert api.params()['status'] == ['open']


@pytest.mark.parametrize(('state', 'code'), [('cancelled', 0), ('finish', 6), ('open', 6), ('', 6)])
def test_gate_trigger_cancel(monkeypatch: pytest.MonkeyPatch, state: str, code: int) -> None:
    api = exchange('gate', monkeypatch)
    api.login()
    api.reply(fx.product('gate'), GATE_PRICE, GATE_PRICE | {'status': state})
    assert run(GATE_CANCEL) == code
    assert [call[0] for call in api.calls] == ['GET', 'GET', 'DELETE']
    assert api.calls[-1][1].endswith('/spot/price_orders/77')


def test_gate_cash_scope(monkeypatch: pytest.MonkeyPatch) -> None:
    api = exchange('gate', monkeypatch)
    assert run(GATE_EXIT.replace(' --sl-limit 89', '')) == 3
    assert run(GATE_EXIT + ' --tp 110 --tp-limit 110') == 3
    assert not api.calls
    api.login()
    for change in ({'account': 'margin'}, {'auto_borrow': True}):
        api.reply(
            fx.product('gate'),
            GATE_PRICE
            | {
                'put': {
                    'account': 'normal',
                    'side': 'sell',
                    'type': 'limit',
                    'amount': '1',
                    **change,
                }
            },
        )
        assert run(GATE_CANCEL) == 1
    assert len(api.calls) == 4


BG_EXIT = (
    fx.prefix('bitget')
    + 'trade place-algo-order --symbol BTCUSDT --side sell --unit base --quantity 1 --tp 110'
)
BG_CANCEL = (
    fx.prefix('bitget') + 'trade cancel-algo-order --symbol BTCUSDT --algo-type plan --algo-id 123'
)
BG_PLAN: dict[str, object] = {
    'orderId': '123',
    'clientOid': fx.CLIENT,
    'side': 'sell',
    'symbol': 'BTCUSDT',
    'triggerPrice': '110',
    'size': '1',
    'planType': 'amount',
    'triggerType': 'fill_price',
    'status': 'not_trigger',
    'orderType': 'market',
}


def bg_page(*items: dict[str, object], more: bool = False, cursor: str = '1') -> dict[str, object]:
    return fx.bitget({'orderList': list(items), 'nextFlag': more, 'idLessThan': cursor})


@pytest.mark.parametrize('timeout', [True, False])
@pytest.mark.parametrize('limit', ['', ' --tp-limit 109'])
def test_bitget_plan_lookup(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], timeout: bool, limit: str
) -> None:
    api = exchange('bitget', monkeypatch)
    api.login()
    api.reply(
        fx.product('bitget'), fx.tick('bitget'), TimeoutError() if timeout else fx.ack('bitget')
    )
    assert run(BG_EXIT + limit) == (6 if timeout else 0)
    placed = json.loads(capsys.readouterr().out)
    order = api.body()
    assert order['planType'] == 'amount'
    assert order['triggerType'] == 'fill_price'
    assert ('executePrice' in order) == bool(limit)
    assert api.calls[-1][1].endswith('/trade/place-plan-order')
    assert len(api.calls) == 3
    api.reply(bg_page(), bg_page(BG_PLAN | {'status': 'executed'}))
    assert run(placed['lookup'].removeprefix('vt '), '') == 0
    assert '/trade/history-plan-order?' in api.calls[-1][1]
    assert json.loads(capsys.readouterr().out)['data'][0]['state'] == 'triggered'


@pytest.mark.parametrize(
    ('reply', 'code'),
    [
        (fx.bitget({'result': 'success'}), 0),
        (fx.bitget({'result': 'unknown'}), 6),
        (TimeoutError(), 6),
    ],
)
def test_bitget_cash_plan_cancel(monkeypatch: pytest.MonkeyPatch, reply: object, code: int) -> None:
    api = exchange('bitget', monkeypatch)
    api.login()
    api.reply(fx.product('bitget'), bg_page(BG_PLAN), reply)
    assert run(BG_CANCEL) == code
    assert api.body() == {'orderId': '123'}
    assert [c[0] for c in api.calls] == ['GET', 'GET', 'POST']


def test_bitget_plan_filter(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    api = exchange('bitget', monkeypatch)
    api.login()
    api.reply(bg_page(BG_PLAN | {'planType': 'total'}))
    assert (
        run(
            fx.prefix('bitget') + 'trade get-open-algo-orders --symbol BTCUSDT --algo-type plan', ''
        )
        == 0
    )
    assert json.loads(capsys.readouterr().out)['data'][0]['quantityUnit'] == 'quote'
    for bad in (
        bg_page(BG_PLAN | {'status': 'executing'}),
        bg_page(BG_PLAN | {'symbol': 'ETHUSDT'}),
        bg_page(BG_PLAN, BG_PLAN),
        bg_page(BG_PLAN, more=True),
    ):
        api.reply(fx.product('bitget'), bad)
        assert run(BG_CANCEL) == 1
    assert all(c[0] == 'GET' for c in api.calls)


def test_plan_cursor_and_unresolved_history(monkeypatch: pytest.MonkeyPatch) -> None:
    api = exchange('bitget', monkeypatch)
    api.login()
    cmd = (
        fx.prefix('bitget') + 'trade get-algo-order --symbol BTCUSDT --algo-type plan --algo-id 123'
    )
    first = [BG_PLAN | {'orderId': str(i), 'clientOid': str(i)} for i in range(300, 200, -1)]
    api.reply(bg_page(*first, more=True, cursor='201'), bg_page(BG_PLAN))
    assert run(cmd, '') == 0
    assert api.params()['idLessThan'] == ['201']
    api.reply(bg_page(*first, more=True, cursor='1'))
    assert run(cmd, '') == 1
    api.reply(bg_page(), bg_page())
    assert run(cmd, '') == 1
    assert len(api.calls) == 5
