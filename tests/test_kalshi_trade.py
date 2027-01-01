"""Kalshi event order V2 requests and ambiguous matching engine receipts."""

import asyncio
import base64
import json
import time
from typing import TYPE_CHECKING

import pytest
from cryptography.hazmat.primitives.asymmetric import ed25519

from votli import create_exchange
from votli.core import transport

from tests.fixtures.kalshi import DATA, KEY, LIVE, OID, ONE, PREFIX, SCOPE, SYMBOL, connect, login
from tests.helpers import run


if TYPE_CHECKING:
    from votli.core.values import Row

    from tests.rest_helpers import Wire


PLACE = (
    PREFIX
    + 'trade place-order'
    + SCOPE
    + ' --quantity 10.01 --unit contract --price 0.52 --side ask --self-trade-prevention taker_at_cross --client-id new'
)
CANCEL = PREFIX + 'trade cancel-order' + SCOPE + ' --order-id ' + OID
AMEND = (
    PREFIX
    + 'trade amend-order'
    + SCOPE
    + ' --order-id '
    + OID
    + ' --price 0.51 --unit contract --quantity 9 --side ask --client-id test --new-client-id changed'
)
ACK: Row = {'client_order_id': 'new', 'order_id': OID, 'ts_ms': 1789000000000}
RECEIPT = ACK | {'fill_count': '0.00', 'remaining_count': '10.01'}
CANCELED = ACK | {'client_order_id': 'test', 'reduced_by': '2.50'}
ENDPOINT = 'https://external-api.kalshi.com/trade-api/v2/portfolio/events/orders'


def response(data: Row, code: int = 201) -> transport.Response:
    return transport.Response(code, json.dumps(data).encode())


@pytest.fixture
def api(monkeypatch: pytest.MonkeyPatch) -> Wire:
    api = connect(monkeypatch)
    login()
    return api


def test_place(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    pub = login()
    assert isinstance(pub, ed25519.Ed25519PublicKey)
    cmd = PLACE + ' --post-only --cancel-on-pause'
    assert run(cmd, '') == 0
    plan = json.loads(capsys.readouterr().out)
    assert plan['priceBasis'] == 'YES'
    assert plan['order']['side'] == 'ask'
    assert plan['order']['price'] == '0.5200'
    assert not api.calls
    api.reply(ONE, ONE, response(RECEIPT))
    assert run(cmd, '--check') == 0
    assert json.loads(capsys.readouterr().out)['exchangeIndex'] == 2
    assert 'KALSHI-ACCESS-SIGNATURE' not in api.calls[0][2]
    assert run(cmd) == 0
    method, url, h, _ = api.calls[-1]
    assert method == 'POST'
    assert url == ENDPOINT
    assert api.body() == {
        'ticker': SYMBOL,
        'side': 'ask',
        'price': '0.5200',
        'count': '10.01',
        'post_only': True,
        'reduce_only': False,
        'client_order_id': 'new',
        'cancel_order_on_pause': True,
        'time_in_force': 'good_till_canceled',
        'self_trade_prevention_type': 'taker_at_cross',
        'exchange_index': 2,
        'subaccount': 2,
    }
    pub.verify(
        base64.b64decode(h['KALSHI-ACCESS-SIGNATURE']),
        (h['KALSHI-ACCESS-TIMESTAMP'] + 'POST/trade-api/v2/portfolio/events/orders').encode(),
    )
    result = json.loads(capsys.readouterr().out)
    assert result['remaining_count'] == '10.01'
    assert result['fill_count'] == '0.00'
    api.reply({'order': LIVE})
    assert run(result['lookup'].removeprefix('vt '), '') == 0


def test_partial(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    api.reply(ONE, response(ACK | {'fill_count': '3.50', 'remaining_count': '0.00'}))
    assert run(PLACE + ' --time-in-force ioc --reduce-only') == 5
    result = json.loads(capsys.readouterr().out)
    assert result['status'] == 'partial'
    assert result['unfilledNotResting'] == '6.51'


def test_accepted_empty(api: Wire, capsys: pytest.CaptureFixture[str]) -> None:
    api.reply(ONE, response(ACK | {'fill_count': '0.00', 'remaining_count': '0.00'}))
    assert run(PLACE + ' --time-in-force ioc') == 0
    assert json.loads(capsys.readouterr().out)['unfilledNotResting'] == '10.01'


@pytest.mark.parametrize(
    'cmd',
    [
        PLACE + ' --time-in-force fok --post-only',
        PLACE + ' --expiration 0',
        PLACE + ' --expiration 1',
        PLACE + ' --reduce-only',
        PLACE.replace('10.01', '1.001'),
        PLACE.replace('0.52', '0.12345'),
        CANCEL.replace(OID, '../id'),
        PLACE.replace(KEY, ' --symbol x/y'),
    ],
)
def test_no_dispatch(api: Wire, cmd: str) -> None:
    assert run(cmd) != 0
    assert not api.calls


def test_bad_reference(api: Wire) -> None:
    with pytest.raises(SystemExit) as failure:
        run(PLACE.replace('new', 'bad!'))
    assert failure.value.code == 2
    assert not api.calls


@pytest.mark.parametrize(
    'change',
    [
        {'exchange_index': None},
        {'status': 'inactive'},
        {'close_time': '2000-01-01T00:00:00Z'},
        {'price_ranges': []},
    ],
)
def test_bad_market(api: Wire, change: Row) -> None:
    api.reply({'market': DATA | change})
    assert run(PLACE) != 0
    assert len(api.calls) == 1


def test_bands(api: Wire) -> None:
    api.reply(ONE, ONE)
    future = int(time.time()) + 900
    assert run(PLACE.replace('0.52', '0.052') + f' --expiration {future}', '--check') == 0
    assert run(PLACE.replace('0.52', '0.152'), '--check') != 0


@pytest.mark.parametrize(
    ('resp', 'code'),
    [
        (OSError(), 6),
        (response(RECEIPT | {'client_order_id': 'other'}), 6),
        (response(RECEIPT | {'fill_count': '1'}), 6),
        (response(ACK), 6),
        (response({'error': {'code': 'order_already_exists'}}, 409), 6),
        (response({'error': {'code': 'order_in_progress'}}, 409), 6),
        (response({'error': {'code': 'fill_or_kill_insufficient_resting_volume'}}, 409), 4),
        (response({'error': {'code': 'invalid_order', 'details': 'private'}}, 400), 4),
    ],
)
def test_once(api: Wire, capsys: pytest.CaptureFixture[str], resp: object, code: int) -> None:
    api.reply(ONE, resp)
    assert run(PLACE + ' --time-in-force fok') == code
    out = capsys.readouterr().out
    assert 'private' not in out
    assert 'get-order-history' in json.loads(out)['lookup']
    assert len(api.calls) == 2


def test_amend(api: Wire) -> None:
    api.reply(ONE, {'order': LIVE}, ACK | {'client_order_id': 'changed', 'remaining_count': '3.5'})
    assert run(AMEND + ' --expiration 0') == 0
    assert api.calls[-1][1] == ENDPOINT + '/' + OID + '/amend?subaccount=2'
    assert api.body() == {
        'ticker': SYMBOL,
        'side': 'ask',
        'count': '9.00',
        'price': '0.5100',
        'exchange_index': 2,
        'expiration_time': 0,
        'client_order_id': 'test',
        'updated_client_order_id': 'changed',
    }


@pytest.mark.parametrize(
    ('resp', 'code'),
    [(CANCELED, 0), (CANCELED | {'reduced_by': '2.00'}, 5), (CANCELED | {'order_id': 'other'}, 6)],
)
def test_cancel(api: Wire, resp: Row, code: int) -> None:
    api.reply(ONE, {'order': LIVE}, resp)
    assert run(CANCEL) == code
    assert api.params() == {'subaccount': ['2'], 'market_ticker': [SYMBOL], 'exchange_index': ['2']}
    assert api.calls[-1][0] == 'DELETE'
    assert not api.calls[-1][3]
    assert api.calls[-1][1].startswith(ENDPOINT + '/' + OID + '?')


@pytest.mark.parametrize(
    'change',
    [
        {'exchange_index': 1},
        {'client_order_id': 'different'},
        {'subaccount_number': 1},
        {'book_side': 'bid', 'outcome_side': 'yes'},
        {'fill_count_fp': '9.50', 'initial_count_fp': '12'},
    ],
)
def test_existing_scope(api: Wire, change: Row) -> None:
    api.reply(ONE, {'order': LIVE | change})
    assert run(AMEND) == 1
    assert [c[0] for c in api.calls] == ['GET', 'GET']


DECREASE = PREFIX + 'trade decrease-order' + SCOPE + ' --order-id ' + OID + ' --unit contract'


@pytest.mark.parametrize(
    ('flag', 'value', 'expected'),
    [('by', '1', '1.50'), ('to', '1.25', '1.25'), ('to', '0', '0.00'), ('by', '2.50', '0.00')],
)
def test_decrease(
    api: Wire, capsys: pytest.CaptureFixture[str], flag: str, value: str, expected: str
) -> None:
    cmd = DECREASE + f' --reduce-{flag} {value}'
    assert run(cmd, '') == 0
    assert not api.calls
    plan = json.loads(capsys.readouterr().out)
    assert len(plan['order']) == 1
    api.reply(ONE, {'order': LIVE}, ACK | {'client_order_id': 'test', 'remaining_count': expected})
    assert run(cmd) == 0
    result = json.loads(capsys.readouterr().out)
    assert result['expectedRemaining'] == expected
    assert result['previousRemaining'] == '2.50'
    assert result['lookup'] == plan['lookup']
    assert api.calls[-1][:2] == ('POST', ENDPOINT + '/' + OID + '/decrease?subaccount=2')
    assert api.body() == plan['order'] | {'exchange_index': 2}
    assert [c[0] for c in api.calls] == ['GET', 'GET', 'POST']


@pytest.mark.parametrize(
    ('reply', 'code'),
    [
        (ACK | {'client_order_id': 'test', 'remaining_count': '1.00'}, 5),
        (ACK | {'client_order_id': 'test', 'remaining_count': '1.75'}, 6),
        (ACK | {'client_order_id': 'mismatch', 'remaining_count': '1.50'}, 6),
        (ACK | {'order_id': 'other', 'remaining_count': '1.50'}, 6),
        (ACK, 6),
        (transport.Response(400, b'{"error":{"code":"invalid_amend_quantity_for_order"}}'), 4),
        (TimeoutError(), 6),
    ],
)
def test_decrease_state(api: Wire, reply: object, code: int) -> None:
    api.reply(ONE, {'order': LIVE}, reply)
    assert run(DECREASE + ' --reduce-by 1') == code
    assert sum(c[0] == 'POST' for c in api.calls) == 1


def test_decrease_invalid(api: Wire) -> None:
    for arg in ('', ' --reduce-to 2 --reduce-by 1', ' --reduce-by 0', ' --reduce-by 1.221'):
        assert run(DECREASE + arg) == 1
    assert not api.calls
    for arg in (' --reduce-to 2.50', ' --reduce-by 2.51', ' --reduce-to 3'):
        api.reply(ONE, {'order': LIVE})
        assert run(DECREASE + arg) == 1
    assert all(c[0] == 'GET' for c in api.calls)


def test_decrease_python(api: Wire) -> None:
    async def invoke() -> None:
        async with create_exchange('kalshi', product='prediction') as ex:
            result = await ex.trade.decrease_order(
                symbol=SYMBOL,
                subaccount=2,
                unit='contract',
                order_id=OID,
                reduce_to='2',
                check=True,
            )
            assert result.final['order'] == {'exchange_index': 2, 'reduce_to': '2.00'}

    api.reply(ONE)
    asyncio.run(invoke())
    assert len(api.calls) == 1
