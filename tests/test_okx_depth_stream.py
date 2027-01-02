import asyncio
import json
from typing import TYPE_CHECKING

import pytest

from votli import OKX
from votli.exchanges.okx.streams import depth

from tests.fixtures.streams import Script
from tests.helpers import ID, run


if TYPE_CHECKING:
    from votli.core.values import Row


ARG = {'channel': 'books', 'instId': ID}
ACK = {'event': 'subscribe', 'arg': ARG, 'id': '1'}


def change(prior: int, seq: int, bids: list[list[str]], asks: list[list[str]]) -> Row:
    return {
        'arg': ARG,
        'action': 'snapshot' if prior == -1 else 'update',
        'data': [
            {'seqId': seq, 'prevSeqId': prior, 'ts': '1789300000012', 'bids': bids, 'asks': asks}
        ],
    }


def test_depth_delta_and_reset(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    ws = Script()
    ws.install(monkeypatch)
    ws.push(
        ACK,
        change(-1, 10, [['99', '3'], ['98', '4']], [['101', '2']]),
        change(10, 10, [], []),
        change(10, 12, [['99.00', '0']], [['100', '1']]),
        change(12, 3, [['99', '5']], []),
    )
    assert run('market watch-order-book --symbol ' + ID, '--max-events 3 --limit 1') == 0
    a, b, c, final = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert [step['sequence'] for step in [a, b, c]] == ['10', '12', '3']
    assert b['bids'] == [{'price': '98', 'quantity': '4'}]
    assert b['asks'] == [{'price': '100', 'quantity': '1'}]
    assert c['bids'] == [{'price': '99', 'quantity': '5'}]
    assert c['quantityUnit'] == 'contract'
    assert final['gaps'] == 0
    assert ws.closed == 1


def test_late_subscriber_and_gap(monkeypatch: pytest.MonkeyPatch) -> None:
    ws = Script()
    ws.install(monkeypatch)

    async def check() -> None:
        async with OKX() as ex:
            stream = ex.market.watch_order_book(symbol=ID, follow=True, limit=1)
            ws.push(ACK, change(-1, 5, [['5', '1'], ['4', '1']], [['7', '2']]))
            assert (await anext(stream))['sequence'] == '5'
            assert (await ws.request())['op'] == 'subscribe'
            later = [v async for v in ex.market.watch_order_book(symbol=ID, limit=2)]
            assert later[0]['bids'] == [
                {'price': '5', 'quantity': '1'},
                {'price': '4', 'quantity': '1'},
            ]
            ws.push(change(7, 8, [['6', '3']], []), change(8, 9, [], []))
            assert (await anext(stream))['type'] == 'gap'
            remove = await ws.request()
            assert remove['op'] == 'unsubscribe'
            ws.push(ACK | {'id': remove['id'], 'event': 'unsubscribe'})
            retry = await ws.request()
            assert retry['op'] == 'subscribe'
            ws.push(ACK | {'id': retry['id']}, change(-1, 20, [['2', '2']], [['3', '4']]))
            new = await anext(stream)
            assert new['sequence'] == '20'
            assert new['bids'] == [{'price': '2', 'quantity': '2'}]
            await stream.aclose()
            assert ws.closed == 1

    asyncio.run(check())


@pytest.mark.parametrize(
    'frame',
    [
        change(10, 11, [], []),
        change(-1, 8, [['2', '3']], [['2', '4']]),
        change(-1, 9, [['2', '1'], ['2.0', '3']], [['4', '4']]),
        change(-1, 2, [], [['4', '4']]),
        change(-1, 1, [['3', '-2']], [['4', '4']]),
    ],
)
def test_discard_unusable_frame(frame: Row) -> None:
    with pytest.raises(ValueError, match=r'Missing|Duplicate|Incomplete|需要'):
        depth(None, frame)
