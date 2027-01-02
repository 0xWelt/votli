import asyncio
import time
from typing import TYPE_CHECKING

import pytest

from votli import OKX
from votli.core.rest import one, rows

from tests.fixtures.streams import Script
from tests.helpers import ID, run


if TYPE_CHECKING:
    from unittest.mock import Mock

    from votli.core.values import Row


ARG = {'channel': 'open-interest', 'instId': ID}
ACK = {'arg': ARG, 'event': 'subscribe', 'id': '1'}


def update(**changes: str) -> Row:
    return {
        'arg': ARG,
        'data': [
            {
                'instId': ID,
                'instType': 'SWAP',
                'ts': str(time.time_ns() // 1_000_000),
                'oi': '23.1',
                **changes,
            }
        ],
    }


def test_interest_views(monkeypatch: pytest.MonkeyPatch, wire: Mock) -> None:
    socket = Script()
    socket.install(monkeypatch)

    async def check() -> None:
        async with OKX() as ex:
            replies = ex.market.watch_open_interest(symbol=ID, follow=True)
            stale = update(ts=str(time.time_ns() // 1_000_000 - 8000))
            fresh = update(oiCcy='1.03', oiUsd='123.12345')
            socket.push(ACK, stale, fresh, stale, fresh, update(oi='0'))
            initial = await anext(replies)
            assert 'baseAmount' not in one(rows(initial['data']))
            assert not one(rows(ex.session_status()['views']))['reusable']
            assert (await anext(replies))['type'] == 'open_interest'
            observed = (await ex.market.get_open_interest(symbol=ID)).final
            assert observed['transport'] == 'ws'
            assert observed['quantityUnit'] == 'contract'
            assert observed['baseUnit'] == ID.split('-', maxsplit=1)[0]
            data = one(rows(observed['data']))
            assert data['openInterest'] == '23.1'
            assert data['baseAmount'] == '1.03'
            assert data['usdValue'] == '123.12345'
            assert one(rows((await anext(replies))['data']))['openInterest'] == '0'
            await replies.aclose()

    asyncio.run(check())
    assert socket.sent.get_nowait()['args'] == [ARG]
    wire.connect.assert_not_called()
    wire.credentials.assert_not_called()


@pytest.mark.parametrize(
    'bad',
    [
        {'instType': 'FUTURES'},
        {'instId': 'BTC-USDT-SWAP'},
        {'oi': '-1'},
        {'ts': 'bad'},
        {'oiUsd': 'nan'},
    ],
)
def test_invalid_interest(monkeypatch: pytest.MonkeyPatch, bad: dict[str, str]) -> None:
    socket = Script()
    socket.install(monkeypatch)
    socket.push(ACK, update(**bad))
    assert run('market watch-open-interest --symbol ' + ID, '') == 1
