import asyncio
import json
from typing import TYPE_CHECKING

import pytest

from votli import OKX
from votli.exchanges.okx.streams import quote

from tests.fixtures.streams import Script
from tests.helpers import ID, run


if TYPE_CHECKING:
    from unittest.mock import Mock


TICK = {
    'instId': ID,
    'instType': 'SWAP',
    'last': '10.1',
    'askPx': '10.2',
    'bidPx': '10',
    'ts': '1789300000012',
}
ARG = {'channel': 'tickers', 'instId': ID}


def test_quote_cli(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], wire: Mock
) -> None:
    socket = Script()
    socket.install(monkeypatch)
    socket.push(
        {'event': 'subscribe', 'arg': ARG, 'id': '1'},
        {'arg': ARG, 'data': [TICK, TICK, TICK | {'ts': '1789300000011'}, TICK | {'last': '10.2'}]},
    )
    assert run('market watch-ticker --symbol ANTUSDT', '--max-events 2') == 0
    first, second, done = [json.loads(s) for s in capsys.readouterr().out.splitlines()]
    assert first['data'] == [
        {'last': '10.1', 'askPx': '10.2', 'bidPx': '10', 'ts': '1789300000012'}
    ]
    assert second['data'][0]['last'] == '10.2'
    assert done['received'] == 2
    assert done['gaps'] == 0
    wire.connect.assert_not_called()
    wire.credentials.assert_not_called()


@pytest.mark.parametrize(
    ('bad', 'reason'),
    [
        ({'instId': 'BTC-USDT-SWAP'}, 'Unrelated quote'),
        ({'instType': 'SPOT'}, 'Unrelated quote'),
        ({'askPx': 'NaN'}, '需要'),
        ({'bidPx': '-1'}, '需要'),
        ({'last': '0'}, '必须大于零'),
        ({'ts': None}, 'Expected an exchange timestamp'),
    ],
)
def test_quote_validation(bad: dict[str, object], reason: str) -> None:
    with pytest.raises(ValueError, match=reason):
        quote(TICK | bad, ID)


def test_quotes_and_trades_share_only_socket(monkeypatch: pytest.MonkeyPatch) -> None:
    socket = Script()
    socket.install(monkeypatch)

    async def check() -> None:
        async with OKX() as exchange:
            tick = exchange.market.watch_ticker(symbol=ID)
            trades = exchange.market.watch_trades(symbol=ID)
            readers = asyncio.gather(anext(tick), anext(trades))
            for _ in range(2):
                req = await socket.request()
                arg = req['args'][0]
                raw = (
                    TICK
                    if arg['channel'] == 'tickers'
                    else TICK
                    | {'tradeId': '1', 'count': '2', 'px': '10', 'sz': '5', 'side': 'sell'}
                )
                socket.push(
                    {'id': req['id'], 'event': 'subscribe', 'arg': arg}, {'arg': arg, 'data': [raw]}
                )
            a, b = await readers
            assert (a['type'], b['type']) == ('ticker', 'trade')
            assert len(socket.opened) == 1
            await tick.aclose()
            assert socket.closed == 0
            await trades.aclose()
            assert socket.closed == 1

    asyncio.run(check())
