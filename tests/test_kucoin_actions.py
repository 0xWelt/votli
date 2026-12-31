"""One native write, followed by an independent read of the selected scope."""

import json
from typing import TYPE_CHECKING

import pytest

from tests.helpers import run
from tests.rest_helpers import Wire
from tests.test_kucoin import MARGIN, MODE, ORDER, POS, SPEC, SYM, F, good, signed
from tests.test_kucoin_history import page
from tests.test_kucoin_stops import ALGO


if TYPE_CHECKING:
    from collections.abc import Mapping


CANCEL = F + 'trade cancel-all-orders --symbol XBTUSDTM --order-kind '
CLOSE = F + 'trade close-position --symbol XBTUSDTM --position-side short --margin-mode cross'
HEDGE = POS | {'positionSide': 'SHORT'}
LONG = POS | {'positionSide': 'LONG', 'currentQty': 3}
CANCELED = good({'cancelledOrderIds': ['1234']})
ACCEPTED = good({'orderId': '12'})


@pytest.fixture
def api(monkeypatch: pytest.MonkeyPatch) -> Wire:
    conn = Wire(monkeypatch, 'kucoin', 'api-futures.kucoin.com')
    conn.login()
    return conn


def active(*items: Mapping[str, object]) -> dict[str, object]:
    return page(*(dict(i) for i in items), pageSize=100)


def test_preview(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    assert run(CANCEL + 'all') == 3
    assert run(CANCEL + 'ordinary', '') == 0
    assert run(CANCEL + 'algo', '') == 0
    capsys.readouterr()
    assert run(CLOSE, '') == 0
    plan = json.loads(capsys.readouterr().out)['order']
    assert plan['closeOrder']
    assert plan['positionSide'] == 'SHORT'
    assert not api.calls


@pytest.mark.parametrize(
    ('kind', 'record', 'route'), [('ordinary', ORDER, 'v3/orders'), ('algo', ALGO, 'v1/stopOrders')]
)
def test_cancel(api: Wire, kind: str, record: dict[str, object], route: str) -> None:
    api.reply(good(SPEC), active(record), CANCELED, active())
    assert run(CANCEL + kind) == 0
    assert len(api.calls) == 4
    assert api.calls[1][1] == api.calls[-1][1]
    assert api.calls[1][1].split('?')[0].endswith('/v1/' + route.split('/')[1])
    assert api.params(1)['status'] == ['active']
    method, url, headers, body = api.calls[2]
    path = f'/api/{route}?symbol={SYM}'
    assert method == 'DELETE'
    assert url.endswith(path)
    assert not body
    assert headers['KC-API-SIGN'] == signed(
        (headers['KC-API-TIMESTAMP'] + 'DELETE' + path).encode()
    )


@pytest.mark.parametrize(
    ('responses', 'code'),
    [
        ([active()], 0),
        ([active(ALGO)], 1),
        ([active(ORDER, ORDER)], 1),
        ([active(ORDER | {'symbol': 'ETHUSDTM'})], 1),
        ([page(dict(ORDER), pageSize=100, totalNum=2)], 1),
        ([active(ORDER), TimeoutError()], 6),
        ([active(ORDER), good({'cancelledOrderIds': ['11']})], 6),
        ([active(ORDER), CANCELED, active(ORDER)], 6),
        ([active(ORDER), CANCELED, TimeoutError()], 6),
    ],
)
def test_cancel_safety(api: Wire, responses: list[object], code: int) -> None:
    api.reply(good(SPEC), *responses)
    assert run(CANCEL + 'ordinary') == code
    assert sum(c[0] == 'DELETE' for c in api.calls) == int(code == 6)


@pytest.mark.parametrize('net', [True, False])
def test_native_close(api: Wire, net: bool, capsys: pytest.CaptureFixture[str]) -> None:
    before = [POS] if net else [LONG, HEDGE]
    after = [] if net else [LONG]
    api.reply(
        *map(good, [SPEC, {'positionMode': int(not net)}, MARGIN, before]), ACCEPTED, good(after)
    )
    assert run(CLOSE + (' --position-mode one-way' if net else '')) == 0
    body = api.body(4)
    assert body == {
        'type': 'market',
        'closeOrder': True,
        'positionSide': 'BOTH' if net else 'SHORT',
        'symbol': SYM,
        'marginMode': 'CROSS',
        'clientOid': body['clientOid'],
    }
    assert api.calls[4][1].endswith('/api/v1/orders')
    result = json.loads(capsys.readouterr().out)
    assert result['positionFlat']
    assert result['ordId'] == '12'
    assert '--order-id 12' in result['orderLookup']


@pytest.mark.parametrize(
    ('replies', 'code'),
    [
        ([good([LONG])], 0),
        ([good([POS])], 1),
        ([good([HEDGE, HEDGE])], 1),
        ([good([HEDGE | {'crossMode': False}])], 1),
        ([good([HEDGE]), TimeoutError()], 6),
        ([good([HEDGE]), ACCEPTED, good([HEDGE])], 6),
        ([good([HEDGE]), ACCEPTED, TimeoutError()], 6),
    ],
)
def test_close_safety(api: Wire, replies: list[object], code: int) -> None:
    api.reply(good(SPEC), good(MODE), good(MARGIN), *replies)
    assert run(CLOSE) == code
    assert sum(c[0] == 'POST' for c in api.calls) == int(code == 6)


def test_opposite_net(api: Wire) -> None:
    api.reply(*map(good, [SPEC, {'positionMode': 0}, MARGIN, [POS | {'currentQty': 2}]]))
    assert run(CLOSE + ' --position-mode one-way') == 1
    assert all(c[0] == 'GET' for c in api.calls)
