import asyncio
import json
from typing import TYPE_CHECKING

import pytest

from votli import OKX
from votli.core.events import Exit
from votli.core.rest import one, rows
from votli.exchanges.okx import streams

from tests.fixtures.private_streams import ACK, ARG, LOGIN, install
from tests.fixtures.streams import Script
from tests.helpers import ID, reply, run


if TYPE_CHECKING:
    from unittest.mock import Mock

    from votli.core.values import Row


TOPIC = {'channel': 'candle1Dutc', 'instId': ID}
READY = {'arg': TOPIC, 'id': '1', 'event': 'subscribe'}
CMD = 'market watch-candles --interval 1d --symbol ' + ID


def bar(final: str, close: str = '10', stamp: str = '1789084800000') -> Row:
    return {'arg': TOPIC, 'data': [[stamp, '10', '12', '9', close, '13', '2', '20', final]]}


def test_native_early_candle_and_revisions(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], wire: Mock
) -> None:
    ws = Script()
    ws.install(monkeypatch)
    ws.push(
        bar('0'),
        READY,
        bar('0'),
        bar('0', '11'),
        bar('1', '12'),
        bar('0'),
        bar('0', '11', '1789171200000'),
    )
    assert run(CMD, '--max-events 4 --duration 3') == 0
    out = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    bars = [event['data'][0] for event in out[:-1]]
    assert [v['closed'] for v in bars] == [False, False, True, False]
    assert [v['close'] for v in bars] == ['10', '11', '12', '11']
    assert bars[0]['quoteVolume'] == '20'
    assert bars[0]['volume'] == '13'
    assert out[-1]['received'] == 4
    assert ws.opened == [streams.CANDLES.endpoint]
    assert ws.sent.get_nowait()['args'] == [TOPIC]
    wire.connect.assert_not_called()
    wire.credentials.assert_not_called()


@pytest.mark.parametrize(
    'frames',
    [
        [bar('0'), {'event': 'error', 'id': '1', 'code': '60012'}],
        [READY, bar('2')],
        [READY, bar('1', '20')],
    ],
)
def test_unconfirmed_and_invalid_candles(
    frames: list[object], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    ws = Script()
    ws.install(monkeypatch)
    ws.push(*frames)
    assert run(CMD, '--duration 2') == Exit.FAILED
    assert 'data' not in json.loads(capsys.readouterr().out)


def test_unsupported_bar_is_never_computed(wire: Mock) -> None:
    assert run('market watch-candles --symbol ' + ID, '--interval 7m') == Exit.UNSUPPORTED
    assert run('--transport ws market get-candles --symbol ' + ID, '') == Exit.UNSUPPORTED
    wire.connect.assert_not_called()


def test_public_and_authenticated_business_feeds_are_separate(
    monkeypatch: pytest.MonkeyPatch, wire: Mock
) -> None:
    ws = install(monkeypatch)
    wire.http.getresponse.side_effect = [reply(), reply()]

    async def check() -> None:
        async with OKX() as ex:
            public = ex.market.watch_candles(symbol=ID, follow=True, interval='1d')
            ws.push(READY, bar('1'))
            assert (await anext(public))['type'] == 'candle'
            assert (await ws.request())['op'] == 'subscribe'
            private = ex.trade.watch_algo_orders(symbol=ID, follow=True)
            # Two sockets need independent inboxes even though their URL is the same.
            second = Script()
            second.install(monkeypatch)
            second.push(LOGIN, ACK | {'arg': ARG | {'channel': 'orders-algo'}})
            assert (await anext(private))['type'] == 'snapshot'
            assert (await second.request())['op'] == 'login'
            assert (await second.request())['op'] == 'subscribe'
            assert ws.opened == second.opened
            assert [v['private'] for v in rows(ex.session_status()['connections'])] == [False, True]
            await private.aclose()
            assert second.closed == 1
            assert ws.closed == 0
            ws.push(bar('0', '11', '1789171200000'))
            assert one(rows((await anext(public))['data']))['close'] == '11'
            await public.aclose()

    asyncio.run(check())
