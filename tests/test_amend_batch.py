import json
from urllib.parse import urlsplit

import pytest

from tests import test_bybit as by
from tests import test_gate as gt
from tests.binance_fixtures import ORDER
from tests.helpers import PRODUCT, run
from tests.public import HOSTS, SYMBOLS
from tests.rest_helpers import Wire
from tests.test_binance_submit import CONFIG, INFO
from tests.test_trading import EXISTING


CHANGE = {
    'okx': ('99', '3', '/api/v5/trade/amend-batch-orders'),
    'binance': ('95300', '0.003', '/fapi/v1/batchOrders'),
    'gate': ('2001', '1.1', gt.ROUTE + 'batch_amend_orders'),
    'bybit': ('99000', '0.002', '/v5/order/amend-batch'),
}


def cmd(v: str) -> str:
    price, size, _ = CHANGE[v]
    unit = 'contract' if v in ('okx', 'gate') else 'base'
    return f'--venue {v} trade amend-batch-orders --symbol {SYMBOLS[v]} --unit {unit} --order 123 {price} {size} --order 456 {price} {size}'


def preflight(v: str) -> list[object]:
    if v == 'gate':
        return [gt.PRODUCT, [gt.TICKER], gt.ACCOUNT, gt.ORDER, gt.ORDER | {'id': 456}]
    if v == 'bybit':
        return [
            by.page(by.PRODUCT),
            by.page(by.TICKER),
            by.reply(by.KEY),
            *[by.page(by.EXISTING | {'orderId': str(i)}) for i in (123, 456)],
        ]
    if v == 'binance':
        orders = [ORDER, ORDER | {'orderId': 456, 'clientOrderId': 'open.456'}]
        return [INFO, CONFIG, *orders, *orders, INFO]
    product = {'code': '0', 'data': [PRODUCT]}
    orders = [{'code': '0', 'data': [EXISTING | {'ordId': str(i)}]} for i in (123, 456)]
    return [
        product,
        {'code': '0', 'data': [{'posMode': 'long_short_mode'}]},
        *orders,
        *orders,
        product,
    ]


def result(v: str, case: str) -> object:
    if case == 'timeout':
        return TimeoutError()
    ok = case != 'partial'
    if v == 'gate':
        good = gt.ORDER | {'succeeded': True, 'size': '-1.1', 'price': '2001'}
        return [
            good | {'id': 456}
            if ok
            else {'id': 456, 'succeeded': False, 'label': 'INVALID_PARAM_VALUE'},
            good,
        ]
    if v == 'okx':
        return {
            'code': '0' if ok else '2',
            'data': [
                {'ordId': '456', 'sCode': '0' if ok else '51000'},
                {'ordId': '123', 'sCode': '0'},
            ],
        }
    if v == 'binance':
        new = ORDER | {'price': '95300', 'origQty': '0.003'}
        return [
            new,
            new | {'orderId': 456, 'clientOrderId': 'open.456'}
            if ok
            else {'code': -2011, 'msg': 'rejected'},
        ]
    return by.page({'orderId': '123'}, {'orderId': '456'}) | {
        'retExtInfo': {'list': [{'code': 0}, {'code': 0 if ok else 110001}]}
    }


@pytest.mark.parametrize('v', list(CHANGE))
@pytest.mark.parametrize('case', ['accepted', 'partial', 'timeout'])
def test_amend(
    v: str, case: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    api = Wire(monkeypatch, v, HOSTS[v])
    api.login()
    assert run(cmd(v), '') == 0
    assert not api.calls
    assert len(json.loads(capsys.readouterr().out)['orders']) == 2
    api.reply(*preflight(v), result(v, case))
    code = run(cmd(v))
    out = capsys.readouterr()
    res = json.loads(out.out)
    assert code == {'accepted': 0, 'partial': 5, 'timeout': 6}[case], res
    assert res['status'] == ('unknown' if case == 'timeout' else case)
    assert [i['ordId'] for i in res['results']] == ['123', '456']
    if case == 'partial':
        assert [i['status'] for i in res['results']] == ['accepted', 'rejected']
    assert 'fake-key' not in out.out + out.err
    assert not api.queue
    assert len([c for c in api.calls if c[0] != 'GET']) == 1
    method, url, _, body = api.calls[-1]
    assert urlsplit(url).path == CHANGE[v][2]
    if v == 'binance':
        assert method == 'PUT'
        assert not body
        assert json.loads(api.params()['batchOrders'][0])[0] == {
            'symbol': 'BTCUSDT',
            'orderId': 123,
            'price': '95300',
            'quantity': '0.003',
            'side': 'SELL',
        }
    if v == 'okx':
        assert json.loads(body)[1]['cxlOnFail'] is False
    if v == 'gate':
        assert json.loads(body)[0] == {'size': '-1.1', 'order_id': 123, 'price': '2001'}
    if v == 'bybit':
        assert json.loads(body)['request'][0]['qty'] == '0.002'


def test_invalid_and_unsupported(monkeypatch: pytest.MonkeyPatch) -> None:
    api = Wire(monkeypatch, 'binance', HOSTS['binance'])
    assert run(cmd('binance').replace('binance', 'bitget'), '') == 3
    assert run(cmd('binance') + ''.join(f' --order {n} 90000 0.002' for n in range(1, 5)), '') == 3
    assert run(cmd('binance').replace(' 0.003', ' -').replace('--unit base', ''), '') == 0
    for command in [
        cmd('okx').replace('456', '123'),
        cmd('okx').replace('99 3', '- -'),
        cmd('binance').replace('--unit base', ''),
    ]:
        with pytest.raises(SystemExit) as error:
            run(command, '')
        assert error.value.code == 2
    assert not api.calls


def test_cancel_risk(monkeypatch: pytest.MonkeyPatch) -> None:
    api = Wire(monkeypatch, 'gate', HOSTS['gate'])
    api.login()
    api.reply(*preflight('gate')[:-1], gt.ORDER | {'id': 456, 'left': '-0.4'})
    assert run(cmd('gate')) == 1
    assert all(r[0] == 'GET' for r in api.calls)
