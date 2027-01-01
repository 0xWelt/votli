import json
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

import pytest

from tests import test_bitget as bg
from tests import test_bybit as by
from tests import test_gate as gt
from tests.binance_fixtures import ALGO, ORDER
from tests.helpers import PERPETUAL_ADAPTERS, run
from tests.public import SYMBOLS, public


if TYPE_CHECKING:
    from tests.rest_helpers import Wire


KINDS = {
    'binance': ('ordinary', 'algo'),
    'bitget': ('ordinary', 'trigger'),
    'gate': ('ordinary', 'algo'),
    'bybit': ('ordinary', 'algo', 'all'),
}


def command(venue: str, kind: str) -> str:
    return f'--venue {venue} trade cancel-all-orders --symbol {SYMBOLS[venue]} --order-kind {kind}'


def snapshot(v: str, kind: str, *, empty: bool = False) -> object:
    algo = kind != 'ordinary'
    if v == 'binance':
        return [] if empty else [ALGO if algo else ORDER]
    if v == 'gate':
        return [] if empty else [gt.PLAN if algo else gt.ORDER]
    if v == 'bitget':
        record = bg.PLAN | {'planType': 'normal_plan'} if algo else bg.ORDER
        return bg.reply({'entrustedList': [] if empty else [record]})
    return by.page() if empty else by.page(by.TRIGGER if algo else by.ORDER)


def accepted(v: str, kind: str) -> object:
    if v == 'binance':
        return {'code': 200, 'msg': 'The operation of cancel all open order is done.'}
    if v == 'gate':
        return [
            (gt.ORDER if kind == 'ordinary' else gt.PLAN)
            | {'status': 'finished', 'finish_as': 'cancelled'}
        ]
    if v == 'bitget':
        return bg.reply({'successList': [{'orderId': '123'}], 'failureList': []})
    return by.reply({'success': '1', 'list': [{'orderId': 'abc-123'}]})


def verify_wire(api: Wire, kind: str) -> None:
    indexes = [i for i, c in enumerate(api.calls) if c[0] != 'GET']
    assert len(indexes) == 1
    index = indexes[0]
    method, url, _, _ = api.calls[index]
    path = urlsplit(url).path
    if api.venue == 'binance':
        assert method == 'DELETE'
        assert path == (
            '/fapi/v1/allOpenOrders' if kind == 'ordinary' else '/fapi/v1/algoOpenOrders'
        )
        assert api.params(index)['symbol'] == ['BTCUSDT']
    elif api.venue == 'gate':
        assert method == 'DELETE'
        assert path == gt.ROUTE + ('orders' if kind == 'ordinary' else 'price_orders')
        assert api.params(index) == {'contract': [gt.SYMBOL]}
    elif api.venue == 'bitget':
        assert method == 'POST'
        assert path.endswith('/batch-cancel-orders' if kind == 'ordinary' else '/cancel-plan-order')
        assert api.body(index) == {
            'symbol': 'BTCUSDT',
            'marginCoin': 'USDT',
            'productType': 'USDT-FUTURES',
            **({'planType': 'normal_plan'} if kind == 'trigger' else {}),
        }
    else:
        assert method == 'POST'
        assert path == '/v5/order/cancel-all'
        assert api.body(index) == {
            'symbol': 'BTCUSDT',
            'category': 'linear',
            **(
                {}
                if kind == 'all'
                else {'orderFilter': 'Order' if kind == 'ordinary' else 'StopOrder'}
            ),
        }


@pytest.mark.parametrize(('venue', 'kind'), [(v, k) for v, ks in KINDS.items() for k in ks])
@pytest.mark.parametrize('case', ['preview', 'done', 'empty', 'stale', 'timeout'])
def test_cancel(
    venue: str,
    kind: str,
    case: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert PERPETUAL_ADAPTERS[venue].capabilities.cancel_all_kinds == KINDS[venue]
    api = public(monkeypatch, venue)
    cmd = command(venue, kind)
    if case == 'preview':
        assert run(cmd, '') == 0
        preview = json.loads(capsys.readouterr().out)
        assert preview['scope'] == 'symbol'
        assert preview['orderKind'] == kind
        assert not api.calls
        return
    api.login()
    api.reply(snapshot(venue, kind, empty=case == 'empty'))
    if case == 'timeout':
        api.reply(TimeoutError())
    elif case != 'empty':
        api.reply(accepted(venue, kind), snapshot(venue, kind, empty=case == 'done'))
    assert run(cmd) == (6 if case in ('stale', 'timeout') else 0)
    out = capsys.readouterr()
    assert 'fake-' not in out.out + out.err
    data = json.loads(out.out)
    assert data['scopeEmpty'] == (None if case == 'timeout' else case != 'stale')
    assert not api.queue
    if case == 'empty':
        assert data['status'] == 'unchanged'
        assert all(c[0] == 'GET' for c in api.calls)
    else:
        verify_wire(api, kind)


@pytest.mark.parametrize(
    ('venue', 'kind'),
    [
        ('okx', 'ordinary'),
        ('binance', 'all'),
        ('gate', 'all'),
        ('bitget', 'algo'),
        ('bybit', 'trigger'),
    ],
)
def test_no_expansion(venue: str, kind: str, monkeypatch: pytest.MonkeyPatch) -> None:
    api = public(monkeypatch, venue)
    assert run(command(venue, kind)) == 3
    assert not api.calls


def test_bybit_bound(monkeypatch: pytest.MonkeyPatch) -> None:
    api = public(monkeypatch, 'bybit')
    api.login()
    for i in range(10):
        api.reply(
            by.page(*(by.ORDER | {'orderId': f'order-{i}-{n}'} for n in range(50)), cursor=str(i))
        )
    assert run(command('bybit', 'ordinary')) == 3
    assert all(call[0] == 'GET' for call in api.calls)
    assert not api.queue


def test_partial(monkeypatch: pytest.MonkeyPatch) -> None:
    api = public(monkeypatch, 'bitget')
    api.login()
    api.reply(
        bg.reply({'entrustedList': [bg.ORDER, bg.ORDER | {'orderId': '888'}]}),
        bg.reply(
            {
                'successList': [{'orderId': '123'}],
                'failureList': [{'orderId': '888', 'errorCode': '40762'}],
            }
        ),
        bg.reply({'entrustedList': [bg.ORDER | {'orderId': '888'}]}),
    )
    assert run(command('bitget', 'ordinary')) == 5
    verify_wire(api, 'ordinary')


def test_wrong_symbol(monkeypatch: pytest.MonkeyPatch) -> None:
    api = public(monkeypatch, 'gate')
    api.login()
    api.reply([gt.ORDER | {'contract': 'BTC_USDT'}])
    assert run(command('gate', 'ordinary')) == 1
    assert all(call[0] == 'GET' for call in api.calls)
