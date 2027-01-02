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


ARG = {'channel': 'funding-rate', 'instId': ID}
ACK = {'id': '1', 'event': 'subscribe', 'arg': ARG}


def update(**values: str) -> Row:
    return {
        'arg': ARG,
        'data': [
            {
                'instType': 'SWAP',
                'instId': ID,
                'fundingRate': '-0.0002',
                'settState': 'settled',
                **values,
            }
        ],
    }


def test_funding_boundary(monkeypatch: pytest.MonkeyPatch, wire: Mock) -> None:
    ws = Script()
    ws.install(monkeypatch)

    async def check() -> None:
        async with OKX() as ex:
            now = time.time_ns() // 1_000_000
            due = now + 3600000
            new = {
                'ts': str(now - 61000),
                'fundingTime': str(due),
                'nextFundingTime': str(due + 3600000),
            }
            ws.push(
                ACK,
                update(ts=str(now - 100000), fundingTime=str(due)),
                update(ts=str(now - 70000), fundingTime=str(now - 1000)),
                update(**new, settState='processing'),
                update(**new),
            )
            stream = ex.market.watch_funding_rate(symbol=ID, follow=True)
            for _ in range(2):
                assert (await anext(stream))['type'] == 'funding_rate'
                assert not one(rows(ex.session_status()['views']))['reusable']
            for state in ('processing', 'settled'):
                await anext(stream)
                current = (await ex.market.get_funding_rate(symbol=ID)).final
                assert current['transport'] == 'ws'
                assert current['count'] == 1
                rate = one(rows(current['data']))
                assert rate['kind'] == 'current'
                assert rate['rate'] == '-0.0002'
                assert rate['nextFundingTime'] == due
                assert rate['settlementState'] == state
            await stream.aclose()

    asyncio.run(check())
    assert ws.sent.get_nowait()['args'] == [ARG]
    wire.connect.assert_not_called()
    wire.credentials.assert_not_called()


@pytest.mark.parametrize(
    'change',
    [
        {'instType': 'FUTURES'},
        {'instId': 'BTC-USDT-SWAP'},
        {'fundingRate': '', 'nextFundingRate': '0.1'},
        {'fundingTime': 'bad'},
        {'ts': 'bad'},
        {'settState': 'other'},
    ],
)
def test_reject_invalid_rate(change: dict[str, str], monkeypatch: pytest.MonkeyPatch) -> None:
    ws = Script()
    ws.install(monkeypatch)
    data = {'ts': '1789200000100', 'fundingTime': '1789210000000'} | change
    ws.push(ACK, update(**data))
    assert run('market watch-funding-rate --symbol ' + ID, '') == 1
