"""Gate v4 USDT perpetual market data with decimal contracts."""

import json
import time
from typing import TYPE_CHECKING

from votli.core import models as m
from votli.core.errors import RejectedError
from votli.core.rest import invalid, row, rows, text, unique
from votli.core.streams import Ack, Gap, Message
from votli.core.values import epoch_ms
from votli.exchanges.gate import market
from votli.exchanges.gate.client import DECIMAL
from votli.products.market.prints import RecentIds, trade


if TYPE_CHECKING:
    from collections.abc import AsyncGenerator

    import aiohttp

    from votli.core.streams import Feed
    from votli.core.values import Row


TRADES = 'futures.trades'


class Public:
    endpoint = 'wss://fx-ws.gateio.ws/v4/ws/usdt'
    headers = DECIMAL
    control_limit = 5
    control_window = 1.0

    def control(self, key: str, topic: str, *, subscribe: bool) -> Row:
        return self.control_many(key, (topic,), subscribe=subscribe)

    def control_many(self, key: str, topics: tuple[str, ...], *, subscribe: bool) -> Row:
        channel = topics[0].partition(':')[0]
        if any(t.partition(':')[0] != channel for t in topics):
            raise RejectedError('Mixed Gate channels')
        payload = [t.split(':')[1] for t in topics]
        return {
            'id': int(key),
            'time': int(time.time()),
            'channel': channel,
            'event': 'subscribe' if subscribe else 'unsubscribe',
            'payload': payload,
        }

    def decode(self, raw: str) -> Ack | tuple[Message, ...] | None:
        frame = row(json.loads(raw, object_pairs_hook=unique, parse_constant=invalid))
        if frame.get('error'):
            raise RejectedError('Gate subscription failed')
        channel = text(frame.get('channel'))
        if channel == 'futures.pong':
            return None
        if channel != TRADES:
            raise RejectedError('Unknown Gate channel')
        op = frame.get('event')
        if op in ('subscribe', 'unsubscribe'):
            payload = frame.get('payload')
            key = frame.get('id')
            if type(key) is not int or not isinstance(payload, list) or not payload:
                raise RejectedError('Invalid Gate acknowledgement')
            return Ack(
                str(key),
                topics=tuple(channel + ':' + text(s) for s in payload),
                accepted=row(frame.get('result')).get('status') == 'success',
                subscribed=op == 'subscribe',
            )
        if op != 'update':
            raise RejectedError('Unexpected Gate event')
        stamp = epoch_ms(frame.get('time_ms'))
        return tuple(
            Message(
                channel + ':' + text(item.get('contract')),
                {'item': item, 'ts': stamp},
                buffer_until_ready=True,
            )
            for item in rows(frame.get('result'))
        )

    async def ping(self, socket: aiohttp.ClientWebSocketResponse) -> None:
        await socket.send_json({'channel': 'futures.ping', 'time': int(time.time())})


PUBLIC = Public()


async def topics(symbols: tuple[str, ...], channel: str) -> dict[str, str]:
    for symbol in symbols:
        await market.instrument(symbol)
    return {channel + ':' + symbol: symbol for symbol in symbols}


async def trades(feed: Feed, req: m.WatchTrades) -> AsyncGenerator[Row]:
    mapping = await topics(req.symbols, TRADES)
    seen = {s: RecentIds() for s in req.symbols}
    async with feed.listen(tuple(mapping)) as queue:
        while True:
            msg = await queue.get()
            if isinstance(msg, RejectedError):
                raise msg
            if isinstance(msg, Gap):
                yield msg.for_symbols(req.symbols)
                continue
            symbol = mapping[msg.topic]
            item = row(msg.data['item'])
            size = text(item.get('size'))
            tick = trade(
                m.GetRecentTrades(symbol=symbol),
                item.get('contract'),
                item.get('id'),
                item.get('price'),
                size.removeprefix('-'),
                'sell' if size.startswith('-') else 'buy',
                item.get('create_time_ms'),
            )
            if not seen[symbol].duplicate(tick):
                yield {'type': 'trade', 'instId': symbol, 'data': [tick]}
