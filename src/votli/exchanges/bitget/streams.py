"""Bitget Classic V2 public USDT futures channels."""

import json
from typing import TYPE_CHECKING

from votli.core import models as m
from votli.core.errors import RejectedError, UnsupportedError
from votli.core.rest import invalid, row, rows, text, unique
from votli.core.streams import Ack, Gap, Message
from votli.exchanges.bitget import market
from votli.products.market.prints import RecentIds, trade


if TYPE_CHECKING:
    from collections.abc import AsyncGenerator

    import aiohttp

    from votli.core.streams import Feed
    from votli.core.values import Row


PRODUCT = 'USDT-FUTURES'


class Public:
    endpoint = 'wss://ws.bitget.com/v2/ws/public'
    control_limit = 240
    control_window = 3600.0
    control_spacing = 0.125
    ping_interval = 30.0

    def control(self, key: str, topic: str, *, subscribe: bool) -> Row:
        return self.control_many(key, (topic,), subscribe=subscribe)

    def control_many(self, _key: str, topics: tuple[str, ...], *, subscribe: bool) -> Row:
        args = []
        for topic in topics:
            channel, symbol = topic.split(':')
            args.append({'instType': PRODUCT, 'channel': channel, 'instId': symbol})
        return {'op': 'subscribe' if subscribe else 'unsubscribe', 'args': args}

    def decode(self, raw: str) -> Ack | Message:
        frame = row(json.loads(raw, object_pairs_hook=unique, parse_constant=invalid))
        event = frame.get('event')
        if event == 'error':
            raise RejectedError('Bitget channel rejected')
        arg = row(frame.get('arg'))
        if arg.get('instType') != PRODUCT:
            raise RejectedError('Unexpected Bitget product')
        topic = text(arg.get('channel')) + ':' + text(arg.get('instId'))
        if event in ('subscribe', 'unsubscribe'):
            return Ack(
                None,
                topic,
                accepted=frame.get('code', '00000') == '00000',
                subscribed=event == 'subscribe',
            )
        if event is not None or frame.get('action') not in ('snapshot', 'update'):
            raise RejectedError('Unexpected Bitget event')
        return Message(topic, frame, buffer_until_ready=True)

    async def ping(self, socket: aiohttp.ClientWebSocketResponse) -> None:
        await socket.send_str('ping')

    def pong(self, raw: str) -> bool:
        return raw == 'pong'


PUBLIC = Public()


async def topics(symbols: tuple[str, ...], channel: str) -> dict[str, str]:
    mapping = {channel + ':' + symbol: symbol for symbol in symbols}
    if len(json.dumps(PUBLIC.control_many('', tuple(mapping), subscribe=False)).encode()) > 4096:
        raise UnsupportedError('Oversized Bitget subscription')
    for symbol in symbols:
        await market.instrument(symbol)
    return mapping


async def trades(feed: Feed, req: m.WatchTrades) -> AsyncGenerator[Row]:
    mapping = await topics(req.symbols, 'trade')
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
            for item in rows(msg.data.get('data')):
                tick = trade(
                    m.GetRecentTrades(symbol=symbol),
                    item.get('symbol', symbol),
                    item.get('tradeId'),
                    item.get('price'),
                    item.get('size'),
                    item.get('side'),
                    item.get('ts'),
                )
                if not seen[symbol].duplicate(tick):
                    yield {'type': 'trade', 'instId': symbol, 'data': [tick]}
