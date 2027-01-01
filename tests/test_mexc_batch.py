"""Native maker batches: verify row identity without trusting the order of either response."""

import json

import pytest

from votli.exchanges.mexc import read
from votli.exchanges.mexc.batch import NativeBatch

from tests.helpers import run
from tests.rest_helpers import Wire
from tests.test_mexc import LEVEL, ORDER, SPEC, SYM, TICK, F, good


BATCH = (
    F
    + 'trade place-batch-orders --symbol BTC_USDT --unit contract --side sell --margin-mode cross --position-side short --order 51000 1 --order 52000 2'
)
CMD = BATCH + ' --self-trade-prevention cancel-maker'
A = {'errorCode': 0, 'orderId': '111'}
B = {'errorCode': 0, 'orderId': '222'}
D = {
    'symbol': SYM,
    'price': 51000,
    'vol': 1,
    'orderType': 1,
    'side': 3,
    'openType': 2,
    'leverage': 7,
    'externalOid': 'a',
    'orderId': 111,
}
E = D | {'externalOid': 'b', 'orderId': 222, 'vol': 2, 'price': 52000}
PREFLIGHT = [good(SPEC), good(TICK), good(1), good([LEVEL])]


@pytest.fixture
def api(monkeypatch: pytest.MonkeyPatch) -> Wire:
    ids = iter(['a', 'b'] * 3)
    monkeypatch.setattr(NativeBatch, 'new_id', staticmethod(lambda: next(ids)))
    conn = Wire(monkeypatch, 'mexc', 'api.mexc.com')
    conn.login()
    return conn


def test_eligibility(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit):
        run(BATCH, '')
    capsys.readouterr()
    assert run(CMD, '') == 0
    info = json.loads(capsys.readouterr().out)
    assert info['accountRequired'] == 'market-maker'
    assert info['selfTradePrevention'] == 'cancel-maker'
    assert [o['externalOid'] for o in info['nativeOrders']] == ['a', 'b']
    assert run(CMD.replace('51000 1', '51000 1 40000 60000'), '') == 3
    assert run(CMD.replace('mexc', 'gate'), '') == 3
    assert run(CMD + 49 * ' --order 53000 1', '') == 3
    assert not api.calls


def test_maker_batch(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    api.reply(*PREFLIGHT, good([B, A]), good([D, E]))
    assert run(CMD) == 0
    result = json.loads(capsys.readouterr().out)
    assert [(r['clOrdId'], r['ordId']) for r in result['results']] == [('a', '111'), ('b', '222')]
    assert len(api.calls) == 6
    assert api.calls[4][1].endswith('/order/submit_batch')
    assert api.calls[4][0] == 'POST'
    assert api.calls[5][0] == 'GET'
    assert '/order/batch_query?' in api.calls[5][1]
    assert api.params(5)['order_ids'] == ['222,111']
    payload = json.loads(api.calls[4][3])
    assert [(r['externalOid'], r['price'], r['vol']) for r in payload] == [
        ('a', '51000', '1'),
        ('b', '52000', '2'),
    ]
    for r in payload:
        assert r['leverage'] == 7
        assert r['stpMode'] == 2
        assert r['positionMode'] == 1
        assert r['type'] == 1


@pytest.mark.parametrize(
    ('failure', 'code'), [({'externalOid': 'b', 'errorCode': 2003}, 5), ({'errorCode': 2003}, 6)]
)
def test_partial(api: Wire, capsys: pytest.CaptureFixture[str], failure: object, code: int) -> None:
    api.reply(*PREFLIGHT, good([failure, A]), good([D]))
    assert run(CMD) == code
    first, second = json.loads(capsys.readouterr().out)['results']
    assert first['ordId'] == '111'
    assert second['status'] == ('rejected' if code == 5 else 'unknown')
    if code == 6:
        assert second['lookup'].endswith('--client-id b')


@pytest.mark.parametrize(
    'responses',
    [
        [TimeoutError()],
        [good([A, A])],
        [good([B, A]), TimeoutError()],
        [good([B, A]), {'success': False, 'code': 2001}],
        [good([B, A]), good([D, D])],
        [good([B, A]), good([D])],
        [good([B, A]), good([D | {'symbol': 'ETH_USDT'}, E])],
        [good([B, A]), good([D, E | {'price': 1}])],
        [good([B, A | {'externalOid': 'b'}]), good([D, E])],
    ],
)
def test_unconfirmed_no_replay(api: Wire, responses: list[object]) -> None:
    api.reply(*PREFLIGHT, *responses)
    assert run(CMD) == 6
    assert sum(c[0] == 'POST' for c in api.calls) == 1


def test_net_conflict(api: Wire) -> None:
    api.reply(
        good(SPEC),
        good(TICK),
        good(2),
        good([LEVEL]),
        good([{'symbol': SYM, 'positionType': 1, 'holdVol': 2}]),
    )
    assert run(CMD + ' --position-mode one-way') == 1
    assert all(c[0] == 'GET' for c in api.calls)


CANCEL = F + 'trade cancel-all-orders --symbol BTC_USDT --order-kind '
OTHER = ORDER | {'symbol': 'ETH_USDT', 'orderId': '85'}
PENDING = {'id': '8', 'symbol': SYM, 'state': 1, 'isFinished': 0}
ACCEPTED = {'success': True, 'code': 0}


def test_scope(api: Wire) -> None:
    for kind in ('ordinary', 'tp-sl'):
        assert run(CANCEL + kind, '') == 0
    for kind in ('all', 'algo', 'trigger'):
        assert run(CANCEL + kind) == 3
    with pytest.raises(SystemExit):
        run(CANCEL.replace('BTC_USDT', 'ALL') + 'ordinary')
    assert not api.calls


def test_second_page_only(
    api: Wire, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(read, 'OPEN_PAGE', 2)
    first = [OTHER, OTHER | {'orderId': '86'}]
    api.reply(good(SPEC), good(first), good([ORDER]), ACCEPTED, good(first), good([]))
    assert run(CANCEL + 'ordinary') == 0
    result = json.loads(capsys.readouterr().out)
    assert result['events'][0]['before']['orderIds'] == ['1234']
    assert result['scopeEmpty']
    assert api.params(2)['page_num'] == ['2']
    assert api.params(5)['page_num'] == ['2']
    assert api.calls[3][1].endswith('/order/cancel_all')
    assert json.loads(api.calls[3][3]) == {'symbol': SYM}
    assert len(api.calls) == 6


def test_protection_scope(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    api.reply(good(SPEC), good([PENDING]), ACCEPTED, good([]))
    assert run(CANCEL + 'tp-sl') == 0
    assert '/stoporder/list/orders?' in api.calls[1][1]
    assert api.calls[2][1].endswith('/stoporder/cancel_all')
    assert json.loads(api.calls[2][3]) == {'symbol': SYM}
    assert json.loads(capsys.readouterr().out)['events'][0]['before']['orderIds'] == ['8']


@pytest.mark.parametrize(
    ('replies', 'code'),
    [
        ([good([OTHER])], 0),
        ([good([ORDER, ORDER])], 1),
        ([good([ORDER]), TimeoutError()], 6),
        ([good([ORDER]), ACCEPTED, good([ORDER])], 6),
        ([good([ORDER]), ACCEPTED, TimeoutError()], 6),
        ([good([ORDER]), ACCEPTED | {'symbol': 'ETH_USDT'}], 6),
    ],
)
def test_verify_cancellation(api: Wire, replies: list[object], code: int) -> None:
    api.reply(good(SPEC), *replies)
    assert run(CANCEL + 'ordinary') == code
    assert sum(call[0] == 'POST' for call in api.calls) == int(code == 6)
