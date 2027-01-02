import asyncio
import json
import time
from typing import TYPE_CHECKING

import pytest

from votli import OKX
from votli.core.rest import one, rows

from tests.fixtures.streams import Script
from tests.helpers import run


if TYPE_CHECKING:
    from unittest.mock import Mock

    from votli.core.values import Row


SYMBOL = 'BTC-USDT-SWAP'
ARG = {'channel': 'index-tickers', 'instId': 'BTC-USDT'}
ACK = {'id': '1', 'event': 'subscribe', 'arg': ARG}


def reading(age: int, /, **changes: str) -> Row:
    return {
        'arg': ARG,
        'data': [
            {
                'instId': 'BTC-USDT',
                'idxPx': '81.90',
                'ts': str(time.time_ns() // 1_000_000 - age),
                **changes,
            }
        ],
    }


def test_index_only_reuses_its_own_view(monkeypatch: pytest.MonkeyPatch, wire: Mock) -> None:
    socket = Script()
    socket.install(monkeypatch)

    async def check() -> None:
        async with OKX() as ex:
            updates = ex.market.watch_index_price(symbol=SYMBOL, follow=True)
            socket.push(ACK, reading(70000), reading(55000))
            await anext(updates)
            assert one(rows(ex.session_status()['views']))['reusable'] is False
            tick = await anext(updates)
            assert tick['indexId'] == 'BTC-USDT'
            assert tick['instId'] == SYMBOL
            result = await ex.market.get_index_price(symbol=SYMBOL)
            assert result.final['transport'] == 'ws'
            price = one(rows(result.final['data']))
            assert price['source'] == 'index'
            assert price['price'] == '81.90'
            assert await socket.request() == {'id': '1', 'op': 'subscribe', 'args': [ARG]}
            mark = {'channel': 'mark-price', 'instId': SYMBOL}
            marks = ex.market.watch_mark_price(symbol=SYMBOL, follow=True)
            first = asyncio.create_task(anext(marks))
            command = await socket.request()
            assert command['args'] == [mark]
            socket.push(
                ACK | {'arg': mark, 'id': command['id']},
                {
                    'arg': mark,
                    'data': [
                        {
                            'instType': 'SWAP',
                            'instId': SYMBOL,
                            'markPx': '99',
                            'ts': str(time.time_ns() // 1_000_000),
                        }
                    ],
                },
            )
            assert (await first)['type'] == 'mark_price'
            with ex.using_transport('ws'):
                observed = await ex.market.get_mark_price(symbol=SYMBOL)
                assert one(rows(observed.final['data']))['price'] == '99'
                assert (
                    one(rows((await ex.market.get_index_price(symbol=SYMBOL)).final['data']))[
                        'price'
                    ]
                    == '81.90'
                )
            await marks.aclose()
            await updates.aclose()

    asyncio.run(check())
    wire.connect.assert_not_called()
    wire.credentials.assert_not_called()


@pytest.mark.parametrize(
    'change', [{'instId': SYMBOL}, {'idxPx': '0', 'markPx': '99'}, {'ts': '1'}]
)
def test_reject_wrong_index(
    change: dict[str, str], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    socket = Script()
    socket.install(monkeypatch)
    socket.push(ACK, reading(0, **change))
    assert run('market watch-index-price --symbol ' + SYMBOL, '') == 1
    assert not json.loads(capsys.readouterr().out)['ok']
