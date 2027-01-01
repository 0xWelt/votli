"""A CLI invocation produces one final document even for interrupted live requests."""

import asyncio
import json
from typing import TYPE_CHECKING

import pytest

from tests.helpers import CLIENT_ID, FAKES, LONG, PRODUCT, reply, run


if TYPE_CHECKING:
    from unittest.mock import Mock


def document(capsys: pytest.CaptureFixture[str], code: int, error: str | None) -> dict:
    stdout, stderr = capsys.readouterr()
    data = json.loads(stdout)
    assert data['schemaVersion'] == 1
    assert data['exitCode'] == code
    assert data['ok'] is (code == 0)
    assert isinstance(data['events'], list)
    if error is None:
        assert data['error'] is None
    else:
        assert data['error']['code'] == error
        assert data['error']['message']
    assert all(secret not in stdout + stderr for secret in (*FAKES, 'DO_NOT_ECHO'))
    return data


@pytest.mark.parametrize(
    ('command', 'venue', 'action'),
    [
        ('--venue DO_NOT_ECHO status', None, None),
        ('--venue binance trade DO_NOT_ECHO', 'binance', None),
        ('--venue binance trade place-order --quantity DO_NOT_ECHO', 'binance', 'place_order'),
        ('market get-ticker --symbol DO_NOT_ECHO', 'okx', 'get_ticker'),
        ('trade get-order --symbol BTC-USDT-SWAP --order-id DO_NOT_ECHO', 'okx', 'get_order'),
        (LONG.replace('0.001', '0'), 'okx', 'place_order'),
        (
            (
                '--product spot trade place-order --symbol BTC-USDT --side buy --unit base'
                ' --quantity 0 --order-type market'
            ),
            'okx',
            'place_order',
        ),
        (
            (
                '--venue hyperliquid --product spot trade place-order --symbol @107 --asset-id 10107'
                ' --address 0x1111111111111111111111111111111111111111 --side buy --unit base'
                ' --quantity 0 --price 10'
            ),
            'hyperliquid',
            'place_order',
        ),
        (
            (
                '--venue forecastex --product prediction trade place-order --account U101'
                ' --symbol 409 --side buy --outcome yes --quantity 0 --unit contract'
                ' --order-type limit --price 0.62 --time-in-force day'
            ),
            'forecastex',
            'place_order',
        ),
        ('status --key DO_NOT_ECHO', None, 'status'),
        ('login --secret DO_NOT_ECHO', None, 'login'),
    ],
)
def test_invalid_arguments(
    command: str,
    venue: str | None,
    action: str | None,
    wire: Mock,
    capsys: pytest.CaptureFixture[str],
) -> None:
    with pytest.raises(SystemExit) as caught:
        run(command, '')
    assert caught.value.code == 2
    result = document(capsys, 2, 'invalid_arguments')
    assert result['venue'] == venue
    assert result['action'] == action
    assert result['events'] == []
    wire.connect.assert_not_called()
    wire.credentials.assert_not_called()


@pytest.mark.parametrize(
    ('command', 'action', 'venue', 'status'),
    [
        ('--venue okx login', 'login', 'okx', 'saved'),
        ('--venue binance logout', 'logout', 'binance', 'not_configured'),
        ('status', 'status', None, 'ok'),
        ('skill install', 'skill.install', None, 'installed'),
        ('skill uninstall', 'skill.uninstall', None, 'unchanged'),
        (LONG, 'place_order', 'okx', 'preview'),
    ],
)
def test_success(
    command: str,
    action: str,
    venue: str | None,
    status: str,
    wire: Mock,
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert run(command, '') == 0
    result = document(capsys, 0, None)
    assert (result['action'], result['venue'], result['status']) == (action, venue, status)
    assert result['events'] == []
    wire.connect.assert_not_called()


@pytest.mark.parametrize(
    ('result', 'exit_code', 'error'),
    [
        (reply({'clOrdId': CLIENT_ID, 'ordId': '123', 'sCode': '0'}), 0, None),
        (reply({'clOrdId': CLIENT_ID, 'sCode': '51501'}, code='1'), 4, 'rejected'),
        (TimeoutError('DO_NOT_ECHO'), 6, 'unknown'),
        (KeyboardInterrupt(), 6, 'unknown'),
        (asyncio.CancelledError(), 6, 'unknown'),
    ],
)
def test_write_outcome(
    result: object,
    exit_code: int,
    error: str | None,
    wire: Mock,
    capsys: pytest.CaptureFixture[str],
) -> None:
    wire.http.getresponse.side_effect = [reply(PRODUCT), wire.config, result]
    assert run() == exit_code
    data = document(capsys, exit_code, error)
    assert data['action'] == 'place_order'
    assert data['status'] == (error or 'accepted')
    assert data['events'][0]['order']['clOrdId'] == CLIENT_ID
    assert data['events'][0]['status'] == 'preview'
    if error == 'unknown':
        assert data['error']['nextAction'] == 'reconcile'
        assert data['lookup'].endswith(f'--client-id {CLIENT_ID}')
    if error == 'rejected':
        assert data['rawResponse']['code'] == '1'
        assert data['sCode'] == '51501'
    assert sum(call.args[0] == 'POST' for call in wire.http.request.call_args_list) == 1


@pytest.mark.parametrize(
    ('failure', 'code', 'reason'),
    [
        (TimeoutError('DO_NOT_ECHO'), 1, 'not_sent'),
        (KeyboardInterrupt(), 130, 'interrupted'),
        (asyncio.CancelledError(), 130, 'interrupted'),
    ],
)
def test_preflight_failure(
    failure: BaseException, code: int, reason: str, wire: Mock, capsys: pytest.CaptureFixture[str]
) -> None:
    wire.http.getresponse.side_effect = [failure]
    assert run() == code
    result = document(capsys, code, reason)
    assert result['status'] == 'not_sent'
    assert result['results'] == [{'clOrdId': CLIENT_ID, 'status': 'not_sent'}]
    assert result['events'][0]['status'] == 'preview'
    assert all(call.args[0] == 'GET' for call in wire.http.request.call_args_list)


def test_unsupported_has_no_fallback(wire: Mock, capsys: pytest.CaptureFixture[str]) -> None:
    cmd = '--venue binance trade place-order --symbol BTCUSDT --side sell --position-side short --margin-mode cross --quantity 1 --unit base --order-type limit --price 90000 --tp 80000'
    assert run(cmd) == 3
    result = document(capsys, 3, 'unsupported')
    assert result['status'] == 'not_sent'
    assert result['supported'] is False
    assert result['error']['capability'] == 'attached_protection'
    assert not result['events']
    wire.connect.assert_not_called()
    wire.credentials.assert_not_called()
