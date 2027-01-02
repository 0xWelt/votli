"""Sign only synthetic requests. Drive both OKX channels at the HTTP boundary."""

import asyncio
import json
from typing import TYPE_CHECKING

from votli.core import transport
from votli.exchanges.okx import private

from tests.fixtures.private_streams import ACK, ARG, LOGIN, install
from tests.fixtures.streams import Script
from tests.helpers import ID


if TYPE_CHECKING:
    from unittest.mock import Mock

    import pytest

    from votli.core.values import Row


ALGO = ARG | {'channel': 'orders-algo'}


class Replay:
    def __init__(self, monkeypatch: pytest.MonkeyPatch, wire: Mock):
        self.wire = wire
        self.orders = install(monkeypatch)
        self.business = Script()
        self.orders.install(
            monkeypatch,
            endpoints={
                private.PRIVATE.endpoint: self.orders,
                private.BUSINESS.endpoint: self.business,
            },
        )
        self.posts: list[bytes] = []
        self.order_updates: list[object] = []
        self.algo_updates: list[object] = []
        intercept = transport.send

        async def exchange(
            method: str, url: str, headers: dict[str, str], body: bytes = b''
        ) -> transport.Response:
            if method == 'POST':
                assert len(self.posts) == 0
                self.posts.append(body)
                assert self.orders.sent.qsize() == 2
                if b'attachAlgoOrds' in body:
                    assert self.business.sent.qsize() == 2
                self.orders.push(*self.order_updates)
                self.business.push(*self.algo_updates)
                # Deliver WS frames while the REST receipt is still in flight.
                await asyncio.sleep(0.01)
            return await intercept(method, url, headers, body)

        monkeypatch.setattr(transport, 'send', exchange)

    def confirm(self) -> None:
        self.orders.push(LOGIN, ACK)
        self.business.push(LOGIN, ACK | {'arg': ALGO})

    def orders_sent(self) -> list[Row]:
        assert len(self.posts) == 1
        payload = json.loads(self.posts[0])
        return payload if isinstance(payload, list) else [payload]


def execution(source: Row, oid: str, **params: str) -> Row:
    return {
        'instType': 'SWAP',
        'instId': ID,
        'ordId': oid,
        'state': 'filled',
        'avgPx': source.get('px', '100'),
        'uTime': '1782000000000',
        'accFillSz': source['sz'],
        **{
            k: source[k]
            for k in ('clOrdId', 'side', 'posSide', 'tdMode', 'ordType', 'sz', 'px')
            if k in source
        },
        **params,
    }
