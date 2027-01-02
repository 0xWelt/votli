"""Foreground requests share transport but never their arguments, permissions or replies."""

import io
import json
import sys
from typing import TYPE_CHECKING

from votli.core import transport

from tests.helpers import ID, LONG, reply, run


if TYPE_CHECKING:
    from unittest.mock import Mock

    import pytest


def test_session_reuses_only_pool(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], wire: Mock
) -> None:
    pools: list[transport.Pool] = []
    original = transport.Pool

    def open_pool(network: transport.Network) -> transport.Pool:
        pool = original(network)
        pools.append(pool)
        return pool

    monkeypatch.setattr(transport, 'Pool', open_pool)
    command = f'market get-ticker --symbol "{ID}"'
    wire.http.getresponse.side_effect = [
        reply({'instId': ID, 'last': price, 'ts': '1789000000000'}) for price in ('101', '102')
    ]
    monkeypatch.setattr(
        sys, 'stdin', io.StringIO(f'{command}\n\nmarket get-ticker\n{command}\nexit\n{command}\n')
    )
    assert run('session', '') == 0
    rows = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert [r['exitCode'] for r in rows] == [0, 2, 0]
    assert 'data' not in rows[1]
    assert [rows[i]['data'][0]['last'] for i in (0, 2)] == ['101', '102']
    assert len(pools) == 1
    assert pools[0].session.closed
    assert wire.http.request.call_count == 2
    wire.credentials.assert_not_called()


def test_session_scope(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], wire: Mock
) -> None:
    preview = LONG.replace('ANTUSDT', ID)
    invalid = [
        'session',
        'login',
        'status',
        'trade get-order --help',
        'market get-ticker -h',
        'market get-ticker --venue binance',
        '--product spot market get-ticker',
        'account get-positions',
        'trade get-order --symbol ' + ID + ' --order-id 123',
        'trade place-order "bad',
        preview + ' --submit',
        preview + ' --precheck',
        preview + ' --check',
    ]
    monkeypatch.setattr(sys, 'stdin', io.StringIO('\n'.join([*invalid, preview])))
    assert run('--venue okx --product usdt_perpetual session', '') == 0
    rows = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert len(rows) == len(invalid) + 1
    assert all(not r['ok'] for r in rows[:-1])
    assert rows[-1]['status'] == 'preview'
    wire.credentials.assert_not_called()
    wire.connect.assert_not_called()
