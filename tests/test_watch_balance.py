import asyncio
import json
from typing import TYPE_CHECKING

import pytest

from votli import OKX
from votli.core.errors import RejectedError
from votli.exchanges.okx import client as api
from votli.exchanges.okx.private_account import Balance

from tests.fixtures.private_streams import ACK, LOGIN, install
from tests.helpers import reply, run


if TYPE_CHECKING:
    from unittest.mock import Mock


TOPIC = {'channel': 'account', 'ccy': 'USDT'}
SUBSCRIBED = ACK | {'arg': TOPIC}
CASH = {'ccy': 'USDT', 'uTime': '1780000000000', 'cashBal': '8', 'eq': '10', 'availBal': '7'}
ZERO = CASH | {'uTime': '1780000000010', 'cashBal': '0', 'eq': '0', 'availBal': '0'}
OTHER = {'ccy': 'BTC', 'eq': '999'}


def test_filtered_updates(
    monkeypatch: pytest.MonkeyPatch, wire: Mock, capsys: pytest.CaptureFixture[str]
) -> None:
    socket = install(monkeypatch)
    wire.http.getresponse.return_value = reply({'details': [CASH, OTHER]})
    socket.push(
        LOGIN,
        SUBSCRIBED,
        {'arg': TOPIC, 'data': [{'details': []}, {'details': [OTHER]}, {'details': [CASH]}]},
        {
            'arg': {'channel': 'account', 'uid': 'hidden'},
            'data': [{'details': [ZERO, OTHER], 'totalEq': '555'}],
        },
    )
    assert run('account watch-balance', '') == 0
    output = capsys.readouterr().out
    assert all(k not in output for k in ('BTC', '555', '999', 'hidden', 'quantityUnit', 'instId'))
    baseline, update, summary = [json.loads(s) for s in output.splitlines()]
    assert socket.sent.get_nowait()['op'] == 'login'
    assert socket.sent.get_nowait()['args'] == [TOPIC]
    assert baseline['data'] == [CASH]
    assert update['type'] == 'balance'
    assert update['ccy'] == 'USDT'
    assert update['data'] == [ZERO]
    assert summary['received'] == 1
    assert wire.http.request.call_args.args[:2] == ('GET', api.BALANCE + '?ccy=USDT')


def test_balance_after_reconnect(monkeypatch: pytest.MonkeyPatch, wire: Mock) -> None:
    socket = install(monkeypatch)
    wire.http.getresponse.side_effect = [reply({'details': []}), reply({'details': [ZERO]})]

    async def check() -> None:
        async with OKX() as ex:
            socket.push(LOGIN, SUBSCRIBED)
            stream = ex.account.watch_balance()
            assert (await anext(stream))['data'] == []
            socket.push(OSError('disconnect'), LOGIN, SUBSCRIBED)
            assert (await anext(stream))['ccy'] == 'USDT'
            recovered = await anext(stream)
            assert recovered['recovery'] is True
            assert recovered['data'] == [ZERO]
            later = CASH | {'uTime': '1780000000020'}
            socket.push({'arg': TOPIC, 'data': [{'details': [CASH]}, {'details': [later]}]})
            assert (await anext(stream))['data'] == [later]
            await stream.aclose()

    asyncio.run(check())


def test_failed_currency_confirmation(monkeypatch: pytest.MonkeyPatch, wire: Mock) -> None:
    socket = install(monkeypatch)
    socket.push(LOGIN, ACK | {'arg': TOPIC | {'ccy': 'BTC'}})

    async def check() -> None:
        async with OKX() as ex:
            with pytest.raises(RejectedError, match='Subscription failed'):
                await anext(ex.account.watch_balance())

    asyncio.run(check())
    wire.http.request.assert_not_called()


@pytest.mark.parametrize(
    'items', [[CASH, CASH], [CASH | {'eq': 'invalid'}], [CASH | {'uTime': ''}]]
)
def test_bad_details(items: list[dict[str, str]]) -> None:
    with pytest.raises(ValueError, match=r'.+'):
        Balance().accept({'details': items})
