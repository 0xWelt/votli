"""HyperCore public feeds keyed by the exact native coin."""

import json
import time
from typing import TYPE_CHECKING

from votli.core import models as m
from votli.core.errors import RejectedError
from votli.core.rest import invalid, row, rows, text, unique
from votli.core.streams import Ack, Gap, Message
from votli.core.values import epoch_ms
from votli.exchanges.hyperliquid import bars, market
from votli.products.market.book import decimal_text
from votli.products.market.candles import advance
from votli.products.market.prices import reference_price
from votli.products.market.prints import RecentIds


if TYPE_CHECKING:
    from collections.abc import AsyncGenerator

    import aiohttp

    from votli.core.streams import Feed
    from votli.core.values import Row


Context = m.WatchTicker | m.WatchMarkPrice | m.WatchFundingRate | m.WatchOpenInterest
BOOK = 'l2Book'
DEPTHS = (market.BOOK_DEPTH,)
VIEWS = ((m.WatchOrderBook, 1500),)
CTX = 'activeAssetCtx'
SPOT_CTX = 'activeSpotAssetCtx'


class Public:
    endpoint = 'wss://api.hyperliquid.xyz/ws'
    control_limit = 3
    control_window = 1.0

    def control(self, key: str, topic: str, *, subscribe: bool) -> Row:
        del key  # Confirmations echo the subscription itself.
        channel, coin, *params = topic.split(':')
        sub = {'type': channel, 'coin': coin}
        if channel == 'candle':
            (sub['interval'],) = params
        return {
            'method': 'subscribe' if subscribe else 'unsubscribe',
            'subscription': sub,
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
            kind = text(sub.get('type'))
            if op not in ('subscribe', 'unsubscribe') or kind not in (
                'trades',
                CTX,
                BOOK,
                'candle',
            ):
                raise RejectedError('Unexpected Hyperliquid confirmation')
            if kind == BOOK and (
                sub.get('nSigFigs') is not None
                or sub.get('mantissa') is not None
                or sub.get('fast', False) is not False
            ):
                raise RejectedError('Unexpected Hyperliquid book parameters')
            topic = kind + ':' + text(sub.get('coin'))
            if kind == 'candle':
                topic += ':' + text(sub.get('interval'))
            return Ack(None, topic, subscribed=op == 'subscribe')
        if channel == 'candle':
            payload = frame.get('data')
            items = rows(payload) if isinstance(payload, list) else [row(payload)]
            return tuple(
                Message(
                    'candle:' + text(item.get('s')) + ':' + text(item.get('i')),
                    item,
                    buffer_until_ready=True,
                )
                for item in items
            )
        if channel == BOOK:
            data = row(frame.get('data'))
            return (Message(BOOK + ':' + text(data.get('coin')), data, buffer_until_ready=True),)
        if channel in (CTX, SPOT_CTX):
            data = row(frame.get('data'))
            return (Message(CTX + ':' + text(data.get('coin')), frame, buffer_until_ready=True),)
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


def asset_event(req: Context, item: Row, coin: str, *, cash: bool) -> Row:
    if item.get('coin', coin) != coin:
        raise RejectedError('Unexpected Hyperliquid context coin')
    ctx = market.asset_fields(item, cash=cash)
    if isinstance(req, m.WatchMarkPrice):
        return reference_price(m.GetMarkPrice(symbol=coin), ctx['markPx'], None) | {
            'type': 'mark_price'
        }
    if isinstance(req, m.WatchOpenInterest):
        return {
            'type': 'open_interest',
            'quantityUnit': 'base',
            'data': [{'openInterest': text(ctx.get('openInterest')), 'timestamp': None}],
        }
    if isinstance(req, m.WatchFundingRate):
        return {
            'type': 'funding_rate',
            'data': [
                {
                    'rate': text(ctx.get('funding')),
                    'kind': 'current',
                    'sourceField': 'funding',
                    'nextFundingTime': None,
                    'timestamp': None,
                }
            ],
        }
    return {'type': 'ticker', 'data': [ctx]}


async def contexts(feed: Feed, req: Context, *, cash: bool) -> AsyncGenerator[Row]:
    (coin,) = req.symbols
    spec = await bars.instrument(coin, cash=cash)
    async with feed.listen(CTX + ':' + coin) as queue:
        while True:
            msg = await queue.get()
            if isinstance(msg, RejectedError):
                raise msg
            if isinstance(msg, Gap):
                yield msg.for_symbols(req.symbols)
                continue
            if msg.data.get('channel') != (SPOT_CTX if cash else CTX):
                raise RejectedError('Wrong Hyperliquid asset context')
            item = row(row(msg.data.get('data')).get('ctx'))
            yield asset_event(req, item, coin, cash=cash) | {
                'instId': coin,
                'assetId': spec.asset_id,
            }


async def books(feed: Feed, req: m.WatchOrderBook, *, cash: bool) -> AsyncGenerator[Row]:
    (coin,) = req.symbols
    spec = await bars.instrument(coin, cash=cash)
    read = m.GetOrderBook(symbol=coin, limit=req.limit)
    latest = 0
    async with feed.listen(BOOK + ':' + coin) as queue:
        while True:
            msg = await queue.get()
            if isinstance(msg, RejectedError):
                raise msg
            if isinstance(msg, Gap):
                latest = 0
                yield msg.for_symbols(req.symbols)
                continue
            stamp = epoch_ms(msg.data.get('time'))
            if stamp < latest:
                continue
            latest = stamp
            yield market.parse_book(read, spec.asset_id, msg.data) | {'type': 'book'}


async def candles(feed: Feed, req: m.WatchCandles, *, cash: bool) -> AsyncGenerator[Row]:
    (coin,) = req.symbols
    spec = await bars.instrument(coin, cash=cash)
    read = m.GetCandles(symbol=coin, interval=req.interval)
    latest: dict[str, Row] = {}
    async with feed.listen(f'candle:{coin}:{req.interval}') as queue:
        while True:
            msg = await queue.get()
            if isinstance(msg, RejectedError):
                raise msg
            if isinstance(msg, Gap):
                latest.clear()
                yield msg.for_symbols(req.symbols)
                continue
            current = bars.bar(msg.data, read, 0, time.time_ns() // 1_000_000)
            if advance(latest, coin, current):
                yield {
                    'type': 'candle',
                    'interval': req.interval,
                    'instId': coin,
                    'assetId': spec.asset_id,
                    'baseUnit': spec.base,
                    'quoteUnit': spec.quote,
                    'data': [current],
                }
