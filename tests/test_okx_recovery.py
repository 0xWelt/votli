"""Intercept native pagination after a private stream gap."""

import asyncio
from typing import TYPE_CHECKING

import pytest

from votli import OKX
from votli.core.streams import Queue
from votli.exchanges.okx import client as api
from votli.exchanges.okx import private

from tests.fixtures.private_streams import ACK, ARG, FILLED, LIVE, LOGIN, install
from tests.helpers import FAKES, ID, reply


if TYPE_CHECKING:
    from unittest.mock import Mock

    from votli.core.values import Row


def test_order_gap_continues_history(monkeypatch: pytest.MonkeyPatch, wire: Mock) -> None:
    ws = install(monkeypatch)
    page = [FILLED | {'ordId': str(i)} for i in range(200, 100, -1)]
    wire.http.getresponse.side_effect = [reply(LIVE), reply(), reply(*page), reply(FILLED)]

    async def scenario() -> None:
        async with OKX() as ex:
            updates = ex.trade.watch_orders(symbol=ID)
            ws.push(LOGIN, ACK)
            assert (await anext(updates))['type'] == 'snapshot'
            ws.push(OSError('disconnect'), LOGIN, ACK)
            assert (await anext(updates))['type'] == 'gap'
            result = await anext(updates)
            data = result['data']
            assert isinstance(data, list)
            assert len(data) == 101
            assert not result['possiblyTruncated']
            assert data[-1]['ordId'] == '91'
            ws.push({'arg': ARG, 'data': [FILLED, LIVE | {'ordId': '231'}]})
            assert '231' in str((await anext(updates))['data'])
            await updates.aclose()

    asyncio.run(scenario())
    method, url = wire.http.request.call_args.args[:2]
    assert method == 'GET'
    assert url.startswith(api.ORDER_HISTORY + '?')
    assert 'instId=' + ID in url
    assert 'after=101' in url
    assert wire.http.request.call_count == 4


@pytest.mark.parametrize(
    ('path', 'cursor'),
    [
        (api.ALGOS, 'algoId'),
        (api.ALGO_HISTORY, 'algoId'),
        (api.PENDING, 'ordId'),
        (api.FILLS, 'billId'),
    ],
)
def test_scoped_cursor(path: str, cursor: str, monkeypatch: pytest.MonkeyPatch) -> None:
    calls = []

    async def fetch(endpoint: str, symbol: str, _auth: api.Auth, **kwargs: str) -> list[Row]:
        assert endpoint == path
        assert symbol == ID
        calls.append(kwargs)
        return [{cursor: str(i)} for i in (range(105, 5, -1) if len(calls) == 1 else [5])]

    monkeypatch.setattr(private.queries, 'scoped', fetch)
    params = {'ordType': 'trigger', 'state': 'effective'} if path == api.ALGO_HISTORY else {}
    rows, truncated = asyncio.run(
        private.snapshot_pages(path, ID, api.Auth(*FAKES), paginate=True, spot=False, **params)
    )
    assert not truncated
    assert len(rows) == 101
    assert calls == [{'instType': 'SWAP', 'limit': '100', **params}, calls[0] | {'after': '6'}]


@pytest.mark.parametrize(
    'mode', ['missing', 'stalled', 'invalid-next', 'cap', 'disconnect', 'targeted']
)
def test_fill_recovery_boundaries(mode: str, monkeypatch: pytest.MonkeyPatch) -> None:
    calls = []
    queue = Queue()
    tracker = private.Fills(ID)

    def trade(i: int) -> Row:
        return {
            **FILLED,
            'fillSz': '1',
            'fillPx': '101',
            'tradeId': str(i),
            'fillTime': str(1780000000000 + i),
            'billId': str(10 * i),
        }

    async def fetch(endpoint: str, symbol: str, _auth: api.Auth, **kwargs: str) -> list[Row]:
        assert endpoint == api.FILLS
        assert symbol == ID
        calls.append(kwargs)
        if len(calls) == 2:
            assert kwargs['after'] == '20'
            if mode == 'disconnect':
                queue.generation += 1
            if mode == 'invalid-next':
                return [trade(1) | {'billId': 'invalid'}]
            if mode != 'stalled':
                return [trade(1)]
        page = [trade(i) for i in range(101, 1, -1)]
        if mode == 'missing':
            page[-1].pop('billId')
        return page

    monkeypatch.setattr(private.queries, 'scoped', fetch)
    if mode == 'cap':
        monkeypatch.setattr(private, 'MAX_PAGES', 1)
    result = asyncio.run(
        private.baseline_event(tracker, api.Auth(*FAKES), queue, recovery=True, oid='91')
    )
    assert all(c['ordId'] == '91' for c in calls)
    assert len(calls) == (1 if mode in ('cap', 'missing') else 2)
    if mode == 'disconnect':
        assert result is None
        assert not tracker.totals
        return
    assert result
    assert result['possiblyTruncated'] is (mode != 'targeted')
    data = result['data']
    assert isinstance(data, list)
    assert len(data) == (101 if mode == 'targeted' else 100)
    assert data[0]['tradeId'] == ('1' if mode == 'targeted' else '2')
    assert tracker.baseline(trade(3)) is None
