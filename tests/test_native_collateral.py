"""Synthetic isolated collateral adjustments and exact decimal JSON signing."""

import hmac
import json
from decimal import Decimal
from urllib.parse import urlsplit

import pytest

from votli.core.rest import json_body

from tests.fixtures import kucoin as ku
from tests.fixtures import mexc as mx
from tests.helpers import run
from tests.rest_helpers import Wire


Q = '1.123456789012345678'
SPECS = {'kucoin': ku.good(ku.SPEC), 'mexc': mx.good(mx.SPEC)}
KU = ku.POS | {'id': 'id42', 'crossMode': False, 'positionSide': 'SHORT', 'posMargin': '4'}
MX = mx.POS | {'openType': 1, 'im': '4'}
ISO = ku.MARGIN | {'marginMode': 'ISOLATED'}


@pytest.fixture(params=['kucoin', 'mexc'])
def api(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> Wire:
    conn = Wire(
        monkeypatch,
        request.param,
        'api-futures.kucoin.com' if request.param == 'kucoin' else 'api.mexc.com',
    )
    conn.login()
    return conn


def cmd(api: Wire, direction: str = 'add') -> str:
    sym = ku.SYM if api.venue == 'kucoin' else mx.SYM
    return f'--venue {api.venue} account adjust-isolated-margin --symbol {sym} --position-side short --direction {direction} --amount {Q}'


def position(api: Wire, *, amount: str = '4', net: bool = False, change: str = '') -> list[object]:
    if api.venue == 'kucoin':
        pos = KU | {'positionSide': 'BOTH' if net else 'SHORT', 'posMargin': amount}
        delta = {
            'id': {'id': 'other'},
            'closed': {'isOpen': False},
            'side': {'currentQty': 3},
            'mode': {'crossMode': True},
            'size': {'currentQty': -2},
        }
        return [
            ku.good({'positionMode': int(not net)}),
            ku.good(ISO),
            ku.good([pos | delta.get(change, {})]),
        ]
    item = MX | {'im': amount}
    edits = {
        'id': {'positionId': 10},
        'closed': {'state': 2},
        'side': {'positionType': 1},
        'mode': {'openType': 2},
        'size': {'holdVol': 3},
    }
    return [mx.good(2 if net else 1), mx.good([item | edits.get(change, {})])]


def ack(api: Wire, *, reduce: bool = False, net: bool = False) -> object:
    if api.venue == 'mexc':
        return {'success': True, 'code': 0}
    if reduce:
        return ku.good(Q)
    return ku.good(KU | {'positionSide': 'BOTH' if net else 'SHORT'})


def verify(api: Wire, *, reduce: bool, net: bool) -> None:
    [(method, url, headers, body)] = [c for c in api.calls if c[0] == 'POST']
    path = urlsplit(url).path
    payload = json.loads(body, parse_float=Decimal)
    if api.venue == 'mexc':
        assert path.endswith('/position/change_margin')
        assert payload == {
            'positionId': 9,
            'type': 'SUB' if reduce else 'ADD',
            'amount': Decimal(Q),
        }
        raw = ('fake-key' + headers['Request-Time']).encode() + body
        assert headers['Signature'] == hmac.digest(b'fake-secret', raw, 'sha256').hex()
        return
    assert headers['KC-API-SIGN'] == ku.signed(
        (headers['KC-API-TIMESTAMP'] + method + path).encode() + body
    )
    expected = {'symbol': ku.SYM, 'positionSide': 'BOTH' if net else 'SHORT'}
    if reduce:
        assert path.endswith('/margin/withdrawMargin')
        assert payload == expected | {'withdrawAmount': Q}
        assert api.params(4) == {k: [v] for k, v in expected.items()}
    else:
        assert path.endswith('/position/margin/deposit-margin')
        assert len(payload['bizNo']) == 32
        assert payload == expected | {'bizNo': payload['bizNo'], 'margin': Decimal(Q)}


@pytest.mark.parametrize('net', [True, False])
@pytest.mark.parametrize('reduce', [True, False])
def test_exact(api: Wire, net: bool, reduce: bool, capsys: pytest.CaptureFixture[str]) -> None:
    adjust = cmd(api, 'reduce' if reduce else 'add') + (' --position-mode one-way' if net else '')
    assert run(adjust, '') == 0
    assert not api.calls
    capsys.readouterr()
    after = '2.876543210987654322' if reduce else '5.123456789012345678'
    api.reply(SPECS[api.venue], *position(api, net=net))
    if reduce and api.venue == 'kucoin':
        api.reply(ku.good('1.5'))
    api.reply(ack(api, reduce=reduce, net=net), *position(api, amount=after, net=net))
    assert run(adjust) == 0
    verify(api, reduce=reduce, net=net)
    result = json.loads(capsys.readouterr().out)
    assert result['verified']
    assert result['current']['margin'] == after
    assert not api.queue


@pytest.mark.parametrize('change', ['closed', 'side', 'mode'])
def test_scope(api: Wire, change: str) -> None:
    api.reply(SPECS[api.venue], *position(api, net=True, change=change))
    assert run(cmd(api) + ' --position-mode one-way') == 1
    assert all(c[0] == 'GET' for c in api.calls)


@pytest.mark.parametrize('case', ['id', 'size', 'unchanged', 'timeout', 'reread', 'bad-ack'])
def test_uncertainty(api: Wire, case: str) -> None:
    api.reply(SPECS[api.venue], *position(api))
    if case == 'timeout':
        api.reply(TimeoutError())
    elif case == 'bad-ack':
        api.reply(
            ku.good(KU | {'id': 'other'})
            if api.venue == 'kucoin'
            else {'success': True, 'code': 0, 'positionId': 8}
        )
    else:
        after = '4' if case == 'unchanged' else '5.123456789012345678'
        api.reply(ack(api))
        if case == 'reread':
            api.reply(TimeoutError())
        else:
            api.reply(*position(api, amount=after, change=case))
    assert run(cmd(api)) == 6
    assert sum(c[0] == 'POST' for c in api.calls) == 1


def test_max_reduction(monkeypatch: pytest.MonkeyPatch) -> None:
    api = Wire(monkeypatch, 'kucoin', 'api-futures.kucoin.com')
    api.login()
    api.reply(SPECS['kucoin'], *position(api), ku.good('1.123456789012345677'))
    assert run(cmd(api, 'reduce')) == 1
    assert '/margin/maxWithdrawMargin?' in api.calls[-1][1]
    assert all(c[0] == 'GET' for c in api.calls)


def test_encoder() -> None:
    data = {'amount': Decimal(Q), 'name': '", "amount": 4'}
    assert json.loads(json_body(data), parse_float=Decimal) == data
    with pytest.raises(ValueError, match='Invalid exchange decimal'):
        json_body({'margin': Decimal('NaN')})


def test_nested_order_price() -> None:
    ticket = {
        'orders': [
            {'price': Decimal('0.620000000000000001'), 'quantity': 1, 'tag': 'café'},
            {'price': Decimal('0.09')},
        ]
    }
    assert json.loads(json_body(ticket), parse_float=Decimal) == ticket
    assert json_body({'args': [{'v': True}, [1, 'xå']]}) == json.dumps(
        {'args': [{'v': True}, [1, 'xå']]}, separators=(',', ':')
    )
    with pytest.raises(ValueError, match='Invalid exchange decimal'):
        json_body({'orders': [{'price': Decimal('Infinity')}]})
