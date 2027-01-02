"""HyperCore public feeds keyed by the exact native coin."""

import json
from typing import TYPE_CHECKING

from votli.core.errors import RejectedError
from votli.core.rest import invalid, row, rows, text, unique
from votli.core.streams import Ack, Gap, Message
from votli.core.values import epoch_ms
from votli.exchanges.hyperliquid import bars, market
from votli.products.market.book import decimal_text
from votli.products.market.prints import RecentIds


if TYPE_CHECKING:
    from collections.abc import AsyncGenerator

    import aiohttp

    from votli.core import models as m
    from votli.core.streams import Feed
    from votli.core.values import Row


class Public:
    endpoint = 'wss://api.hyperliquid.xyz/ws'
    control_limit = 3
    control_window = 1.0

    def control(self, key: str, topic: str, *, subscribe: bool) -> Row:
        del key  # Confirmations echo the subscription itself.
        channel, coin = topic.split(':')
        return {
            'method': 'subscribe' if subscribe else 'unsubscribe',
            'subscription': {'type': channel, 'coin': coin},
        }

    async def ping(self, socket: aiohttp.ClientWebSocketResponse) -> None:
        await socket.send_json({'method': 'ping'})

    def decode(self, raw: str) -> Ack | tuple[Message, ...] | None:
        frame = row(json.loads(raw, object_pairs_hook=unique, parse_constant=invalid))
        channel = text(frame.get('channel'))
        if channel == 'pong':
            return None
        if channel == 'subscriptionResponse':
            data = row(frame.get('data'))
            op = data.get('method')
            sub = row(data.get('subscription'))
            if op not in ('subscribe', 'unsubscribe') or sub.get('type') != 'trades':
                raise RejectedError('Unexpected Hyperliquid confirmation')
            return Ack(None, 'trades:' + text(sub.get('coin')), subscribed=op == 'subscribe')
        if channel == 'trades':
            return tuple(
                Message('trades:' + text(item.get('coin')), item, buffer_until_ready=True)
                for item in rows(frame.get('data'))
            )
        raise RejectedError('Hyperliquid subscription failed')


PUBLIC = Public()


async def trades(feed: Feed, req: m.WatchTrades, *, cash: bool) -> AsyncGenerator[Row]:
    (coin,) = req.symbols
    spec = await bars.instrument(coin, cash=cash)
    seen = RecentIds()
    async with feed.listen(('trades:' + coin,)) as queue:
        while True:
            msg = await queue.get()
            if isinstance(msg, RejectedError):
                raise msg
            if isinstance(msg, Gap):
                yield msg.for_symbols(req.symbols)
                continue
            item = msg.data
            stamp = epoch_ms(item.get('time'))
            tid = str(market.uint(item.get('tid')))
            side = item.get('side')
            if side not in ('A', 'B'):
                raise RejectedError('Unknown Hyperliquid trade side')
            data = {
                'tradeId': tid,
                'price': decimal_text(item.get('px')),
                'quantity': decimal_text(item.get('sz')),
                'side': side,
                'timestamp': stamp,
            }
            # Each coin has its own subscription. A tid alone is not globally unique.
            if not seen.duplicate({'tradeId': f'{stamp}:{tid}'}):
                yield {
                    'type': 'trade',
                    'instId': coin,
                    'assetId': spec.asset_id,
                    'quantityUnit': spec.quantity_unit,
                    'data': [data],
                }
