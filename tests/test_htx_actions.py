"""An HTX exit must not fan out to other contracts, margin modes or sides."""

import json

import pytest

from votli.exchanges.htx.trade import HTXOrders

from tests.helpers import run
from tests.rest_helpers import Wire
from tests.test_htx import MODE, NET, ORDER, POS, SPEC, SYM, P, ok, v5


CANCEL = P + 'trade cancel-all-orders --symbol BTC-USDT --order-kind '
CLOSE = P + 'trade close-position --symbol BTC-USDT --margin-mode cross --position-side long'
LONG = POS | {'position_side': 'long'}
SHORT = POS | {'position_side': 'short', 'direction': 'sell'}
OTHER = LONG | {'margin_mode': 'isolated'}
ACK = {'order_id': '12', 'client_order_id': '45', 'code': 200}


@pytest.fixture
def api(monkeypatch: pytest.MonkeyPatch) -> Wire:
    monkeypatch.setattr(HTXOrders, 'new_id', staticmethod(lambda: '45'))
    conn = Wire(monkeypatch, 'htx', 'api.hbdm.com')
    conn.login()
    return conn


def test_scope(api: Wire) -> None:
    assert run(CANCEL + 'ordinary', '') == 0
    assert run(CLOSE, '') == 0
    for kind in ['algo', 'all', 'tp-sl', 'trigger']:
        assert run(CANCEL + kind) == 3
    assert not api.calls


def test_ordinary(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    orders = [ORDER | {'order_id': str(i), 'state': 3} for i in range(1, 101)]
    result = [ACK | {'order_id': str(i)} for i in range(100, 0, -1)]
    api.reply(ok([SPEC]), v5(orders), v5(result), v5([]))
    assert run(CANCEL + 'ordinary') == 0
    assert len(api.calls) == 4
    assert api.params(1)['limit'] == ['100']
    assert api.params(3)['contract_code'] == [SYM]
    assert '/v5/trade/cancel_all_orders?' in api.calls[2][1]
    assert api.body(2) == {'contract_code': SYM}
    data = json.loads(capsys.readouterr().out)
    assert data['events'][0]['before']['possiblyTruncated']
    assert data['scopeEmpty']


@pytest.mark.parametrize(
    ('replies', 'code'),
    [
        ([v5([])], 0),
        ([v5([ORDER, ORDER])], 1),
        ([v5([ORDER | {'contract_code': 'ETH-USDT'}])], 1),
        ([v5([ORDER | {'state': 'filled'}])], 1),
        ([v5([ORDER]), v5([ACK, ACK])], 6),
        ([v5([ORDER]), v5([ACK | {'order_id': '33'}])], 6),
        ([v5([ORDER]), v5([ACK | {'code': 1066}])], 6),
        ([v5([ORDER]), v5([ACK]), v5([ORDER])], 6),
        ([v5([ORDER]), TimeoutError()], 6),
    ],
)
def test_cancel_failures(api: Wire, replies: list[object], code: int) -> None:
    api.reply(ok([SPEC]), *replies)
    assert run(CANCEL + 'ordinary') == code
    assert sum(c[0] == 'POST' for c in api.calls) == int(code == 6)


@pytest.mark.parametrize('net', [True, False])
def test_close(api: Wire, net: bool, capsys: pytest.CaptureFixture[str]) -> None:
    remaining = [] if net else [OTHER, SHORT]
    api.reply(
        ok([SPEC]),
        v5(NET if net else MODE),
        v5([POS] if net else [LONG, *remaining]),
        v5(ACK),
        v5(remaining),
    )
    assert run(CLOSE + (' --position-mode one-way' if net else '')) == 0
    assert len(api.calls) == 5
    assert '/v5/trade/position?' in api.calls[3][1]
    assert api.body(3) == {
        'contract_code': SYM,
        'margin_mode': 'cross',
        'position_side': 'both' if net else 'long',
        'client_order_id': '45',
    }
    data = json.loads(capsys.readouterr().out)
    assert data['positionFlat']
    assert '--order-id 12' in data['orderLookup']


@pytest.mark.parametrize(
    ('replies', 'code'),
    [
        ([v5([OTHER, SHORT])], 0),
        ([v5([POS])], 1),
        ([v5([LONG, LONG])], 1),
        ([v5([LONG | {'direction': 'sell'}])], 1),
        ([v5([LONG | {'contract_code': 'BTC-USDT-270101'}])], 1),
        ([v5([LONG]), v5(ACK | {'client_order_id': '777'})], 6),
        ([v5([LONG]), v5(ACK), v5([LONG])], 6),
        ([v5([LONG]), v5(ACK), TimeoutError()], 6),
        ([v5([LONG]), TimeoutError()], 6),
    ],
)
def test_close_failures(api: Wire, replies: list[object], code: int) -> None:
    api.reply(ok([SPEC]), v5(MODE), *replies)
    assert run(CLOSE) == code
    assert sum(c[0] == 'POST' for c in api.calls) == int(code == 6)
