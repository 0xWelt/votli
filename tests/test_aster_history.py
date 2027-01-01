"""Signed V3 reads with fresh in-memory test identities and intercepted requests."""

import asyncio
import json
import sys
from typing import TYPE_CHECKING

import pytest

from votli import create_exchange
from votli.exchanges.aster.history import WEEK

from tests.fixtures.aster import (
    ASSET,
    CASH,
    OID,
    ORDER,
    PERP,
    SYMBOL,
    TIME,
    USER,
    catalog,
    connect,
    endpoint,
    prefix,
    sign,
)
from tests.helpers import run


if TYPE_CHECKING:
    from unittest.mock import Mock


HISTORY = 'trade get-order-history' + ASSET
WINDOW = f' --start-time {TIME} --end-time {TIME + WEEK}'
ORD = ORDER | {'time': TIME, 'updateTime': TIME + 100}


@pytest.mark.parametrize('cash', [True, False])
def test_order_page(
    wire: Mock, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], *, cash: bool
) -> None:
    api = connect(monkeypatch, cash=cash)
    order = ORD if cash else ORD | {'positionSide': 'LONG'}
    api.reply(catalog(cash=cash), [order | {'orderId': int(OID) + 1}, order])
    auth = sign(wire)
    assert run(prefix(cash) + HISTORY + auth + WINDOW + ' --limit 2', '') == 0
    result = json.loads(capsys.readouterr().out)
    assert result['product'] == ('spot' if cash else 'usdt_perpetual')
    assert (result['address'], result['signer']) == (USER, auth.split()[3])
    assert [x['orderId'] for x in result['data']] == [OID, str(int(OID) + 1)]
    assert result['possiblyTruncated']
    assert (result['startMs'], result['endMs']) == (TIME, TIME + WEEK)
    assert api.calls[-1][1].startswith(endpoint(cash) + 'allOrders?')
    assert api.params()['endTime'] == [str(TIME + WEEK - 1)]
    assert api.params()['startTime'] == [str(TIME)]
    assert api.params()['limit'] == ['2']
    assert 'orderId' not in api.params()
    assert 'signature' not in result['nativeFilters']
    wire.credentials.assert_called_once()
    assert len(api.calls) == 2


def test_signed_order_cursor(wire: Mock, monkeypatch: pytest.MonkeyPatch) -> None:
    api = connect(monkeypatch, cash=False)
    api.reply(catalog(), [])
    for stream in (sys.stdout, sys.stderr):
        monkeypatch.setattr(stream, 'isatty', lambda: True)
    _, _, _, signer, _, nonce = sign(wire).split()

    async def check() -> None:
        async with create_exchange('aster', product='usdt_perpetual') as session:
            result = await session.trade.get_order_history(
                address=USER, signer=signer, nonce=int(nonce), symbol=SYMBOL, order_id=OID
            )
            assert result.final['count'] == 0
            assert not result.final['possiblyTruncated']

    asyncio.run(check())
    assert api.params()['orderId'] == [OID]
    assert 'startTime' not in api.params()
    assert 'endTime' not in api.params()


@pytest.mark.parametrize(
    'extra',
    [
        WINDOW + ' --order-id 1',
        ' --order-id 9223372036854775808',
        f' --start-time {TIME}',
        f' --end-time {TIME}',
        f' --start-time {TIME} --end-time {TIME + WEEK + 1}',
        ' --limit 1001',
        ' --limit 0',
    ],
)
def test_offline_order_validation(wire: Mock, monkeypatch: pytest.MonkeyPatch, extra: str) -> None:
    api = connect(monkeypatch, cash=True)
    with pytest.raises(SystemExit) as exc:
        run(CASH + HISTORY + sign(wire) + extra, '')
    assert exc.value.code == 2
    assert not api.calls
    wire.credentials.assert_not_called()


@pytest.mark.parametrize(
    'response',
    [
        [ORD, ORD],
        [ORD | {'symbol': 'OTHER'}],
        [ORD | {'positionSide': 'BOTH'}],
        [ORD | {'user': 'bad'}],
        [ORD | {'signer': 'bad'}],
        [ORD | {'time': TIME - 1}],
        [ORD | {'time': TIME + WEEK, 'updateTime': TIME + WEEK}],
        [ORD | {'updateTime': TIME - 1}],
        [ORDER],
        [ORD, {}],
        [ORD, ORD, ORD],
    ],
)
def test_reject_incomplete_page(
    wire: Mock, monkeypatch: pytest.MonkeyPatch, response: list[object]
) -> None:
    api = connect(monkeypatch, cash=True)
    api.reply(catalog(cash=True), response)
    assert run(CASH + HISTORY + sign(wire) + WINDOW + ' --limit 2', '') == 1
    wire.credentials.assert_called_once()
    assert len(api.calls) == 2


def test_wrong_futures_id(wire: Mock, monkeypatch: pytest.MonkeyPatch) -> None:
    api = connect(monkeypatch, cash=False)
    api.reply(catalog(), [ORD | {'positionSide': 'SHORT'}])
    assert run(PERP + HISTORY + sign(wire) + f' --order-id {int(OID) + 1}', '') == 1
