"""Aster single-use form writes through the external signing boundary."""

import json
from typing import TYPE_CHECKING
from urllib.parse import parse_qs

import pytest

from votli.core import transport

from tests.helpers import run
from tests.test_aster import ASSET, CASH, PERP, catalog, connect, endpoint, prefix
from tests.test_aster_read import ORDER, sign


if TYPE_CHECKING:
    from unittest.mock import Mock

    from votli.core.values import Row


LIMIT = (
    'trade place-order'
    + ASSET
    + ' --order-type limit --side buy --quantity 1 --unit base --price 23.10 --client-id test:1'
)
BUY = (
    'trade place-order'
    + ASSET
    + ' --order-type market --side buy --quantity 15 --unit quote --client-id test:1'
)
NEW = ORDER | {'price': '23.10', 'timeInForce': 'GTC', 'executedQty': '0', 'status': 'NEW'}
LONG = NEW | {'positionSide': 'LONG'}


@pytest.mark.parametrize('cash', [True, False])
def test_preview_then_submit(
    monkeypatch: pytest.MonkeyPatch, wire: Mock, capsys: pytest.CaptureFixture[str], *, cash: bool
) -> None:
    api = connect(monkeypatch, cash=cash)
    command = prefix(cash) + LIMIT + ('' if cash else ' --position-side long') + sign(wire)
    assert run(command, '') == 0
    plan = json.loads(capsys.readouterr().out)
    assert plan['order']['price'] == '23.10'
    assert plan['status'] == 'preview'
    assert not api.calls
    api.reply(catalog(cash=cash), catalog(cash=cash), NEW if cash else LONG)
    assert run(command, '--check') == 0
    assert json.loads(capsys.readouterr().out)['instrumentChecked']
    wire.credentials.assert_not_called()
    assert run(command) == 0
    streams = capsys.readouterr()
    method, url, headers, body = api.calls[-1]
    assert method == 'POST'
    assert url == endpoint(cash) + 'order'
    assert headers['Content-Type'] == 'application/x-www-form-urlencoded'
    params = parse_qs(body.decode())
    assert params['signature'][0] not in streams.out + streams.err
    assert params['newClientOrderId'] == ['test:1']
    assert params['timeInForce'] == ['GTC']
    assert params.get('positionSide') == (None if cash else ['LONG'])
    assert 'reduceOnly' not in params
    assert len(api.calls) == 3
    result = json.loads(streams.out)
    assert result['status'] == 'accepted'
    assert result['orderId'] == str(NEW['orderId'])
    assert result['lookup'].endswith('--client-id=test:1')


def test_quote_order(monkeypatch: pytest.MonkeyPatch, wire: Mock) -> None:
    api = connect(monkeypatch, cash=True)
    api.reply(
        catalog(cash=True),
        NEW
        | {
            'status': 'FILLED',
            'executedQty': '1',
            'cumQuote': '14.9',
            'type': 'MARKET',
            'price': '0',
        },
    )
    assert run(CASH + BUY + sign(wire)) == 0
    params = parse_qs(api.calls[-1][-1].decode())
    assert params['quoteOrderQty'] == ['15']
    assert not {'quantity', 'price', 'timeInForce'} & params.keys()


def test_reduce_order(monkeypatch: pytest.MonkeyPatch, wire: Mock) -> None:
    api = connect(monkeypatch, cash=False)
    api.reply(catalog(), NEW | {'positionSide': 'BOTH', 'reduceOnly': True})
    assert run(PERP + LIMIT + ' --position-side both --reduce-only' + sign(wire)) == 0
    assert parse_qs(api.calls[-1][-1].decode())['reduceOnly'] == ['true']


@pytest.mark.parametrize(
    ('command', 'code'),
    [
        (PERP + LIMIT, 1),
        (PERP + LIMIT + ' --position-side short --reduce-only', 3),
        (CASH + LIMIT + ' --position-side both', 3),
        (CASH + BUY + ' --price 2', 1),
        (CASH + BUY.replace(' buy', ' sell'), 3),
        (PERP + BUY + ' --position-side long', 3),
    ],
)
def test_bad_intent(command: str, code: int, monkeypatch: pytest.MonkeyPatch, wire: Mock) -> None:
    api = connect(monkeypatch, cash=False)
    assert run(command + sign(wire)) == code
    assert not api.calls
    wire.credentials.assert_not_called()


@pytest.mark.parametrize(
    'command',
    [
        LIMIT.replace('23.10', '0.1'),
        LIMIT.replace('23.10', '23.11'),
        LIMIT.replace('quantity 1', 'quantity 2.0001'),
    ],
)
def test_filters(command: str, monkeypatch: pytest.MonkeyPatch, wire: Mock) -> None:
    api = connect(monkeypatch, cash=False)
    api.reply(catalog())
    assert run(PERP + command + ' --position-side long' + sign(wire)) == 1
    wire.credentials.assert_not_called()
    assert len(api.calls) == 1


@pytest.mark.parametrize(
    ('response', 'code'),
    [
        (LONG | {'status': 'PARTIALLY_FILLED', 'executedQty': '0.2'}, 5),
        (LONG | {'clientOrderId': 'other'}, 6),
        (LONG | {'symbol': 'ETHUSDT'}, 6),
        (LONG | {'positionSide': 'SHORT'}, 6),
        (LONG | {'side': 'SELL'}, 6),
        (LONG | {'origQty': '2'}, 6),
        (LONG | {'price': '40'}, 6),
        (LONG | {'status': 'FILLED'}, 6),
        (TimeoutError(), 6),
        (transport.Response(200, b'{"orderId":1,"orderId":2}'), 6),
        (transport.Response(400, b'{"code":-1007}'), 6),
        (transport.Response(503, b'{"code":-2010}'), 6),
        (transport.Response(400, b'{"code":-2010,"orderId":3}'), 6),
        (transport.Response(400, b'{"code":-2010}'), 4),
    ],
)
def test_receipt(
    response: object,
    code: int,
    wire: Mock,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    api = connect(monkeypatch, cash=False)
    api.reply(catalog(), response)
    assert run(PERP + LIMIT + ' --position-side long' + sign(wire)) == code
    result = json.loads(capsys.readouterr().out)
    assert result['status'] == {4: 'rejected', 5: 'partial', 6: 'unknown'}[code]
    assert len(api.calls) == 2
    assert api.calls[-1][0] == 'POST'


@pytest.mark.parametrize(
    ('selector', 'update', 'code'),
    [
        ('--order-id 100008', {'status': 'CANCELED'}, 0),
        ('--client-id test:1', {'status': 'CANCELED'}, 0),
        ('--order-id 4', {'status': 'CANCELED'}, 6),
        ('--client-id wrong', {'status': 'CANCELED'}, 6),
        ('--order-id 100008', {}, 6),
    ],
)
def test_cancel(
    selector: str, update: Row, code: int, wire: Mock, monkeypatch: pytest.MonkeyPatch
) -> None:
    api = connect(monkeypatch, cash=True)
    api.reply(catalog(cash=True), NEW | update)
    assert run(CASH + 'trade cancel-order' + ASSET + ' ' + selector + sign(wire)) == code
    assert api.calls[-1][0] == 'DELETE'
    assert len(api.calls) == 2


def test_lookup_reaches_read_path(
    wire: Mock, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    api = connect(monkeypatch, cash=True)
    api.reply(catalog(cash=True), TimeoutError(), catalog(cash=True), NEW)
    assert run(CASH + LIMIT + sign(wire)) == 6
    streams = capsys.readouterr()
    command = json.loads(streams.out)['lookup'].removeprefix('vt ')
    assert run(command, '') == 0
    assert [call[0] for call in api.calls] == ['GET', 'POST', 'GET', 'GET']
    assert api.params()['origClientOrderId'] == ['test:1']
