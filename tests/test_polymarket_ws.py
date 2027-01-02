"""Polymarket single-outcome subscriptions. No authenticated requests."""

import asyncio
import json
from typing import TYPE_CHECKING

import pytest

from votli import create_exchange
from votli.core.events import Exit

from tests.fixtures import polymarket as fx
from tests.fixtures.streams import Script
from tests.helpers import run


if TYPE_CHECKING:
    from votli.core.values import Row

BOOK = fx.BOOK | {'event_type': 'book', 'epoch': 'publisher', 'seq': 7}
CMD = fx.MARKET + 'watch-order-book' + fx.KEY + fx.OUTCOME


def setup(monkeypatch: pytest.MonkeyPatch, *responses: Row) -> Script:
    api = fx.connect(monkeypatch)
    api.reply(*(responses or (fx.RECORD,)))
    ws = Script()
    ws.install(monkeypatch)
    return ws


def change(seq: int, amount: str = '4') -> Row:
    item = {
        'asset_id': fx.ASSET,
        'epoch': 'publisher',
        'seq': seq,
        'price': '0.41',
        'size': amount,
        'side': 'BUY',
    }
    return {
        'market': fx.CONDITION,
        'event_type': 'price_change',
        'timestamp': str(1798776800000 + seq),
        'price_changes': [item | {'asset_id': '42', 'price': '0.99'}, item],
    }


def test_scoped_levels(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    ws = setup(monkeypatch)
    ws.push(
        change(5), [BOOK | {'asset_id': '42'}, BOOK], change(8), change(8), BOOK, change(9, '0')
    )
    assert run(CMD, '--limit 1 --duration 3 --max-events 3') == 0
    first, edit, deleted, final = [json.loads(s) for s in capsys.readouterr().out.splitlines()]
    assert ws.sent.get_nowait() == {
        'assets_ids': [fx.ASSET],
        'type': 'market',
        'initial_dump': True,
        'custom_feature_enabled': True,
    }
    assert first['version'] == 'v2'
    assert first['outcome'] == fx.ASSET
    assert first['conditionId'] == fx.CONDITION
    assert first['bids'] == [{'price': '0.41', 'quantity': '8.25'}]
    assert edit['bids'] == [{'price': '0.41', 'quantity': '4'}]
    assert deleted['bids'] == [{'price': '0.1', 'quantity': '1'}]
    assert deleted['sequence'] == '9'
    assert final['gaps'] == 0


@pytest.mark.parametrize('change_epoch', [False, True])
def test_gap_waits_for_new_book(monkeypatch: pytest.MonkeyPatch, *, change_epoch: bool) -> None:
    ws = setup(monkeypatch)

    async def check() -> None:
        async with create_exchange('polymarket', product='prediction') as ex:
            stream = ex.market.watch_order_book(symbol='27', outcome=fx.ASSET, follow=True)
            ws.push([BOOK])
            assert (await anext(stream))['sequence'] == '7'
            assert (await ws.request())['type'] == 'market'
            lost = change(8 if change_epoch else 9)
            if change_epoch:
                lost['price_changes'] = [{'asset_id': fx.ASSET, 'epoch': 'restarted', 'seq': 8}]
            ws.push(lost)
            assert (await asyncio.wait_for(anext(stream), 2))['type'] == 'gap'
            assert (await ws.request())['operation'] == 'unsubscribe'
            assert (await ws.request())['operation'] == 'subscribe'
            ws.push(change(10), [BOOK | {'seq': 11}])
            assert (await asyncio.wait_for(anext(stream), 2))['sequence'] == '11'
            await stream.aclose()

    asyncio.run(check())


def test_v1_and_empty_book(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    ws = setup(monkeypatch, fx.RECORD | {'version': 'v1'})
    book = fx.BOOK | {'event_type': 'book', 'asset_id': fx.LEGACY, 'bids': []}
    del book['version']
    ws.push([book])
    assert (
        run(
            fx.MARKET + 'watch-order-book' + fx.KEY,
            '--outcome ' + fx.LEGACY + ' --duration 2 --max-events 1',
        )
        == 0
    )
    first = json.loads(capsys.readouterr().out.splitlines()[0])
    assert first['bids'] == []
    assert first['sequence'] is None
    assert first['version'] == 'v1'
    assert first['warning']


def test_wrong_binding(monkeypatch: pytest.MonkeyPatch) -> None:
    ws = setup(monkeypatch, fx.RECORD, fx.RECORD)
    assert (
        run(fx.MARKET + 'watch-order-book' + fx.KEY, '--outcome ' + fx.LEGACY + ' --duration 1')
        == Exit.FAILED
    )
    assert not ws.opened
    ws.push(BOOK | {'version': 'v1'})
    assert run(CMD, '--duration 2') == Exit.FAILED


def test_dynamic_subscription(monkeypatch: pytest.MonkeyPatch) -> None:
    ws = setup(monkeypatch, fx.RECORD, fx.RECORD, fx.RECORD)

    async def check() -> None:
        async with create_exchange('polymarket', product='prediction') as ex:
            stream = ex.market.watch_order_book(symbol='27', outcome=fx.ASSET, follow=True)
            ws.push([BOOK])
            await anext(stream)
            await ws.request()
            b = ex.market.watch_order_book(symbol='27', outcome='42', follow=True)
            task = asyncio.create_task(anext(b))
            assert (await ws.request())['assets_ids'] == ['42']
            ws.push([BOOK | {'asset_id': '42'}])
            assert (await asyncio.wait_for(task, 2))['outcome'] == '42'
            await b.aclose()
            assert await ws.request() == {'operation': 'unsubscribe', 'assets_ids': ['42']}
            c = ex.market.watch_order_book(symbol='27', outcome=fx.ASSET, follow=True)
            assert (await anext(c))['sequence'] == '7'
            assert ws.sent.empty()
            await stream.aclose()
            assert ws.closed == 0
            await c.aclose()
        assert ws.closed == 1

    asyncio.run(check())
