import asyncio
import json
import time
from typing import TYPE_CHECKING

import pytest

from votli import OKX
from votli.cli.capabilities import describe
from votli.core.rest import one, row, rows

from tests.fixtures.streams import Script
from tests.helpers import ID, run


if TYPE_CHECKING:
    from unittest.mock import Mock

    from votli.core.values import Row


ARG = {'channel': 'mark-price', 'instId': ID}
ACK = {'id': '1', 'arg': ARG, 'event': 'subscribe'}


def update(age: int = 0, /, **kw: str) -> Row:
    return {
        'arg': ARG,
        'data': [
            {
                'instId': ID,
                'instType': 'SWAP',
                'markPx': '50.001',
                'ts': str(time.time_ns() // 1_000_000 - age),
                **kw,
            }
        ],
    }


def test_mark_view(monkeypatch: pytest.MonkeyPatch, wire: Mock) -> None:
    socket = Script()
    socket.install(monkeypatch)

    async def check() -> None:
        async with OKX() as ex:
            old = update(13000)
            valid = update(8500)
            socket.push(ACK, old, old, valid, old, valid, update(markPx='51'))
            stream = ex.market.watch_mark_price(symbol=ID, follow=True)
            assert (await anext(stream))['type'] == 'mark_price'
            assert one(rows(ex.session_status()['views']))['reusable'] is False
            await anext(stream)
            latest = await ex.market.get_mark_price(symbol=ID)
            assert latest.final['transport'] == 'ws'
            price = one(rows(latest.final['data']))
            assert price['source'] == 'mark'
            assert price['price'] == '50.001'
            assert one(rows((await anext(stream))['data']))['price'] == '51'
            socket.push(OSError('lost'))
            assert (await anext(stream))['type'] == 'gap'
            assert one(rows(ex.session_status()['views']))['reusable'] is False
            await stream.aclose()

    asyncio.run(check())
    assert socket.sent.get_nowait()['args'] == [ARG]
    wire.connect.assert_not_called()
    wire.credentials.assert_not_called()


@pytest.mark.parametrize(
    'change', [{'instType': 'FUTURES'}, {'instId': 'BTC-USDT-SWAP'}, {'markPx': '0'}, {'ts': 'bad'}]
)
def test_invalid_mark(change: dict[str, str], monkeypatch: pytest.MonkeyPatch) -> None:
    socket = Script()
    socket.install(monkeypatch)
    socket.push(ACK, update(**change))
    assert run('market watch-mark-price --symbol ' + ID, '') == 1


def test_forced_native_mark(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], wire: Mock
) -> None:
    socket = Script()
    socket.install(monkeypatch)
    socket.push(ACK, update())
    assert run('--transport ws market get-mark-price --symbol ' + ID, '') == 0
    data = json.loads(capsys.readouterr().out)
    assert data['transport'] == 'ws'
    assert data['data'][0]['source'] == 'mark'
    assert run('--venue bybit market watch-mark-price --symbol BTCUSDT', '') == 3
    assert len(socket.opened) == 1
    commands = row(row(describe(OKX)['commands'])['market'])
    assert row(commands['get-mark-price'])['maxAgeMs'] == 12_000
    assert row(commands['get-ticker'])['maxAgeMs'] == 1500
    wire.connect.assert_not_called()
