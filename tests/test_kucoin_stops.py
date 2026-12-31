"""KuCoin uses one order endpoint for ordinary and untriggered conditional orders."""

import json

import pytest

from tests.helpers import run
from tests.rest_helpers import Wire
from tests.test_kucoin import MARGIN, MODE, ORDER, POS, SPEC, F, good


ALGO = ORDER | {
    'stop': 'up',
    'stopPriceType': 'MP',
    'stopPrice': '108',
    'stopTriggered': False,
    'cancelExist': False,
    'private': 'test-only',
}
LOOKUP = F + 'trade get-algo-order --symbol XBTUSDTM --algo-id 1234'
ACTIVE = F + 'trade get-open-algo-orders --symbol XBTUSDTM'
CANCEL = F + 'trade cancel-algo-order --symbol XBTUSDTM --algo-id 1234'


@pytest.fixture
def api(monkeypatch: pytest.MonkeyPatch) -> Wire:
    conn = Wire(monkeypatch, 'kucoin', 'api-futures.kucoin.com')
    conn.login()
    return conn


def test_resolution(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    api.reply(
        good(ALGO), good(ALGO | {'stopTriggered': True, 'isActive': False}), good({'items': [ALGO]})
    )
    for index, cmd in enumerate(
        (LOOKUP, LOOKUP.replace('--algo-id 1234', '--algo-client-id ABC123'), ACTIVE)
    ):
        assert run(cmd, '') == 0
        (data,) = json.loads(capsys.readouterr().out)['data']
        assert data['algoId'] == '1234'
        assert data['stopPriceType'] == 'MP'
        assert data['stopTriggered'] is (index == 1)
        assert 'private' not in data
    assert api.calls[0][1].endswith('/orders/1234')
    assert '/orders/byClientOid?' in api.calls[1][1]
    assert api.params(1)['clientOid'] == ['ABC123']
    assert api.params(2)['status'] == ['active']


def test_order_separation(api: Wire) -> None:
    api.reply(good(ORDER), good(ALGO), good({'items': [ALGO | {'isActive': False}]}))
    assert run(LOOKUP, '') == 1
    assert (
        run(LOOKUP.replace('get-algo-order', 'get-order').replace('--algo-id', '--order-id'), '')
        == 1
    )
    assert run(ACTIVE, '') == 1
    assert all(c[0] == 'GET' for c in api.calls)


@pytest.mark.parametrize(
    'target',
    [
        ORDER,
        ALGO | {'id': '999'},
        ALGO | {'symbol': 'ETHUSDTM'},
        ALGO | {'stopTriggered': True},
        ALGO | {'cancelExist': True},
        ALGO | {'isActive': False},
        ALGO | {'positionSide': 'BOTH'},
        ALGO | {'stopPriceType': ''},
        ALGO | {'stopPrice': '0'},
    ],
)
def test_no_cancel(api: Wire, target: object) -> None:
    api.reply(*map(good, [SPEC, SPEC, MODE, target]))
    assert run(CANCEL) == 1
    assert len(api.calls) == 4
    assert all(c[0] == 'GET' for c in api.calls)


@pytest.mark.parametrize(
    ('reply', 'code'),
    [
        (good({'cancelledOrderIds': ['1234']}), 0),
        (good({'cancelledOrderIds': ['123']}), 6),
        (good({'cancelledOrderIds': ['1234', '123']}), 6),
        (TimeoutError(), 6),
    ],
)
def test_cancel_once(
    api: Wire, capsys: pytest.CaptureFixture[str], reply: object, code: int
) -> None:
    assert run(CANCEL, '') == 0
    assert not api.calls
    capsys.readouterr()
    api.reply(*map(good, [SPEC, SPEC, MODE, ALGO]), reply)
    assert run(CANCEL) == code
    assert len(api.calls) == 5
    assert api.calls[-1][0] == 'DELETE'
    assert api.calls[-1][1].endswith('/api/v1/orders/1234')
    (item,) = json.loads(capsys.readouterr().out)['results']
    assert item['lookup'] == 'vt ' + LOOKUP
    assert item['algoId'] == '1234'


@pytest.mark.parametrize('target', [ALGO, ALGO | {'stop': ''}, ORDER | {'stopTriggered': 'true'}])
def test_no_ordinary_cancel_on_stop(api: Wire, target: object) -> None:
    api.reply(*map(good, [SPEC, SPEC, MODE, target]))
    assert run(F + 'trade cancel-order --symbol XBTUSDTM --order-ids 1234') == 1
    assert all(c[0] == 'GET' for c in api.calls)


SIZE = ' --symbol XBTUSDTM --quantity 2 --unit contract --margin-mode cross --position-side short'
PROTECT = F + 'trade place-algo-order' + SIZE
TRIGGER = (
    F
    + 'trade place-trigger-order'
    + SIZE
    + ' --trigger-direction up --trigger-type mark --trigger-price 115 --order-type market'
)
SELL = TRIGGER + ' --side sell --leverage 3'
HEDGE = POS | {'positionSide': 'SHORT'}
ACK = good({'orderId': '91'})


@pytest.mark.parametrize(
    ('args', 'direction', 'basis', 'kind'),
    [
        (' --tp 94', 'down', 'TP', 'market'),
        (' --sl 111 --sl-type mark --sl-limit 112', 'up', 'MP', 'limit'),
    ],
)
def test_native_stop(
    api: Wire, capsys: pytest.CaptureFixture[str], args: str, direction: str, basis: str, kind: str
) -> None:
    api.reply(*map(good, [SPEC, SPEC, MODE, MARGIN, [HEDGE]]), ACK)
    assert run(PROTECT + args) == 0
    assert api.calls[-1][1].endswith('/api/v1/orders')
    body = api.body()
    assert body['stop'] == direction
    assert body['stopPriceType'] == basis
    assert body['type'] == kind
    assert body['side'] == 'buy'
    assert body['size'] == 2
    assert body['positionSide'] == 'SHORT'
    if kind == 'limit':
        assert body['price'] == '112'
    assert 'leverage' not in body
    assert len(api.calls) == 6
    (receipt,) = json.loads(capsys.readouterr().out)['results']
    assert receipt['lookup'].endswith('get-algo-order --symbol XBTUSDTM --algo-id 91')


def test_stop_unsupported(api: Wire) -> None:
    assert run(PROTECT + ' --tp 94 --sl 111', '') == 3
    with pytest.raises(SystemExit):
        run(TRIGGER + ' --side sell', '')
    assert run(TRIGGER + ' --side buy --leverage 2', '') == 3
    assert not api.calls


def test_too_large(api: Wire) -> None:
    api.reply(*map(good, [SPEC, SPEC, MODE, MARGIN, [HEDGE | {'currentQty': -1}]]))
    assert run(PROTECT + ' --tp 94') == 1
    assert all(c[0] == 'GET' for c in api.calls)


def test_open_trigger(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    api.reply(*map(good, [SPEC, SPEC, MODE, MARGIN, SPEC, SPEC]), ACK)
    assert run(SELL) == 0
    body = api.body()
    assert body['leverage'] == 3
    assert body['stopPrice'] == '115'
    assert body['stopPriceType'] == 'MP'
    assert body['stop'] == 'up'
    assert body['side'] == 'sell'
    assert body['positionSide'] == 'SHORT'
    assert len(api.calls) == 7
    assert api.calls[-1][1].endswith('/api/v1/orders')
    report = json.loads(capsys.readouterr().out)
    assert report['lookup'].endswith('get-algo-order --symbol XBTUSDTM --algo-id 91')


def test_one_way_stop_timeout(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    api.reply(
        *map(good, [SPEC, SPEC, {'positionMode': 0}, MARGIN, [POS], SPEC, SPEC]), TimeoutError()
    )
    assert run(TRIGGER + ' --side buy --position-mode one-way --reduce-only') == 6
    body = api.body()
    assert body['positionSide'] == 'BOTH'
    assert body['reduceOnly'] is True
    assert 'leverage' not in body
    assert body['stopPrice'] == '115'
    assert sum(call[0] == 'POST' for call in api.calls) == 1
    assert json.loads(capsys.readouterr().out)['lookup'].endswith(
        '--algo-client-id ' + str(body['clientOid'])
    )


def test_bad_stop_reference(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    api.reply(*map(good, [SPEC, SPEC, MODE, MARGIN, SPEC, SPEC, {'orderId': 'A1'}]))
    assert run(SELL) == 6
    result = json.loads(capsys.readouterr().out)
    assert 'algoId' not in result
    assert '--algo-client-id' in result['lookup']
    assert len(api.calls) == 7
