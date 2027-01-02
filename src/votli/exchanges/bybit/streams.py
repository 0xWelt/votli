"""Bybit V5 linear perpetual feeds."""

import json
from typing import TYPE_CHECKING

from votli.core import models as m
from votli.core.errors import RejectedError
from votli.core.rest import invalid, row, rows, text, unique
from votli.core.streams import Ack, Gap, Message
from votli.core.values import epoch_ms
from votli.exchanges.bybit import market
from votli.products.market.prints import RecentIds, trade


if TYPE_CHECKING:
    from collections.abc import AsyncGenerator

    import aiohttp

    from votli.core.streams import Feed
    from votli.core.values import Row


class Linear:
    endpoint = 'wss://stream.bybit.com/v5/public/linear'
    control_limit = 5
    control_window = 1.0

    def control(self, key: str, topic: str, *, subscribe: bool) -> Row:
        return self.control_many(key, (topic,), subscribe=subscribe)

    def control_many(self, key: str, topics: tuple[str, ...], *, subscribe: bool) -> Row:
        return {
            'req_id': key,
            'op': 'subscribe' if subscribe else 'unsubscribe',
            'args': list(topics),
        }

    def decode(self, raw: str) -> Ack | Message | None:
        frame = row(json.loads(raw, object_pairs_hook=unique, parse_constant=invalid))
        op = frame.get('op')
        if op in ('subscribe', 'unsubscribe'):
            return Ack(
                text(frame.get('req_id')),
                accepted=frame.get('success') is True,
                subscribed=op == 'subscribe',
            )
        if op == 'pong' or (
            op == 'ping' and frame.get('success') is True and frame.get('ret_msg') == 'pong'
        ):
            return None
        if op is not None:
            raise RejectedError('Unexpected Bybit control')
        epoch_ms(frame.get('ts'))
        return Message(text(frame.get('topic')), frame, buffer_until_ready=True)

    async def ping(self, socket: aiohttp.ClientWebSocketResponse) -> None:
        await socket.send_json({'op': 'ping'})


LINEAR = Linear()


async def topics(symbols: tuple[str, ...], channel: str) -> dict[str, str]:
    # The linear endpoint also carries dated and USDC contracts.
    for symbol in symbols:
        await market.instrument(symbol)
    return {channel + '.' + s: s for s in symbols}


async def trades(feed: Feed, req: m.WatchTrades) -> AsyncGenerator[Row]:
    targets = await topics(req.symbols, 'publicTrade')
    seen = {s: RecentIds() for s in req.symbols}
    async with feed.listen(tuple(targets)) as queue:
        while True:
            msg = await queue.get()
            if isinstance(msg, RejectedError):
                raise msg
            if isinstance(msg, Gap):
                yield msg.for_symbols(req.symbols)
                continue
            symbol = targets[msg.topic]
            if msg.data.get('type') != 'snapshot':
                raise ValueError('Invalid public trade packet')
            for item in rows(msg.data.get('data')):
                tick = trade(
                    m.GetRecentTrades(symbol=symbol),
                    item.get('s'),
                    item.get('i'),
                    item.get('p'),
                    item.get('v'),
                    item.get('S'),
                    item.get('T'),
                )
                if 'BT' in item:
                    if type(item['BT']) is not bool:
                        raise ValueError('Invalid block trade indicator')
                    tick['blockTrade'] = item['BT']
                if not seen[symbol].duplicate(tick):
                    yield {'type': 'trade', 'instId': symbol, 'data': [tick]}
