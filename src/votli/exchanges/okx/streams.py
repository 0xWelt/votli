"""OKX native JSON streams. Aggregated prints retain their last trade ID."""

import json
import re
from collections import OrderedDict
from typing import TYPE_CHECKING

from votli.core import models as m
from votli.core.errors import RejectedError
from votli.core.rest import invalid, one, row, rows, text, unique
from votli.core.streams import Ack, Gap, Message
from votli.core.values import epoch_ms, positive
from votli.exchanges.okx.queries import summary
from votli.products.market.book import merge_levels, snapshot
from votli.products.market.prints import trade


if TYPE_CHECKING:
    from collections.abc import AsyncGenerator

    import aiohttp

    from votli.core.streams import Feed
    from votli.core.values import Row


class Public:
    endpoint = 'wss://ws.okx.com/ws/v5/public'
    control_limit = 480
    control_window = 3600.0

    def control(self, key: str, topic: str, *, subscribe: bool) -> Row:
        channel, symbol = topic.split(':')
        return {
            'id': key,
            'op': 'subscribe' if subscribe else 'unsubscribe',
            'args': [{'channel': channel, 'instId': symbol}],
        }

    def decode(self, raw: str) -> Ack | Message | None:
        if raw == 'pong':
            return None
        frame = row(json.loads(raw, object_pairs_hook=unique, parse_constant=invalid))
        event = frame.get('event')
        if event == 'error':
            return Ack(text(frame.get('id')), accepted=False)
        arg = row(frame.get('arg'))
        topic = text(arg.get('channel')) + ':' + text(arg.get('instId'))
        if event in ('subscribe', 'unsubscribe'):
            return Ack(text(frame.get('id')), topic)
        if event is not None:
            raise ValueError('Unexpected OKX frame')
        return Message(topic, frame)

    async def ping(self, socket: aiohttp.ClientWebSocketResponse) -> None:
        await socket.send_str('ping')


PUBLIC = Public()


def depth(previous: Row | None, frame: Row) -> Row | None:
    item = one(rows(frame.get('data')))
    seq, prior = item.get('seqId'), item.get('prevSeqId')
    if type(seq) is not int or seq < 0 or type(prior) is not int:
        raise ValueError('Invalid OKX sequence')
    if frame.get('action') == 'snapshot' and prior == -1:
        previous = {}
    elif frame.get('action') == 'update' and previous and previous['sequence'] == prior:
        if seq == prior:
            if item.get('bids') == [] and item.get('asks') == []:
                return None
            raise ValueError('Unexpected update without sequence change')
    else:
        raise ValueError('Missing depth snapshot or update')
    bids = merge_levels(previous.get('bids', []), item.get('bids'), 400, bid=True)
    asks = merge_levels(previous.get('asks', []), item.get('asks'), 400, bid=False)
    if not bids or not asks or positive(bids[0][0]) >= positive(asks[0][0]):
        raise ValueError('Incomplete or crossed order book')
    return {'bids': bids, 'asks': asks, 'sequence': seq, 'timestamp': epoch_ms(item.get('ts'))}


async def book(feed: Feed, req: m.WatchOrderBook) -> AsyncGenerator[Row]:
    view = m.GetOrderBook(symbol=req.symbol, limit=req.limit)
    async with feed.listen('books:' + req.symbol, fold=depth) as queue:
        while True:
            msg = await queue.get()
            if isinstance(msg, RejectedError):
                raise msg
            if isinstance(msg, Gap):
                yield {'type': 'gap', 'reason': msg.reason, 'instId': req.symbol}
                continue
            data = msg.data
            bids, asks = data['bids'], data['asks']
            assert isinstance(bids, list)
            assert isinstance(asks, list)
            yield snapshot(
                view, bids[: req.limit], asks[: req.limit], data['timestamp'], data['sequence']
            ) | {'type': 'book'}


def quote(item: Row, symbol: str) -> Row:
    if item.get('instId') != symbol or item.get('instType') != 'SWAP':
        raise ValueError('Unrelated quote')
    for field in ('last', 'bidPx', 'askPx'):
        positive(item.get(field))
    epoch_ms(item.get('ts'))
    return summary(item, 'ticker')


async def ticker(feed: Feed, req: m.WatchTicker) -> AsyncGenerator[Row]:
    previous: Row | None = None
    async with feed.listen('tickers:' + req.symbol) as queue:
        while True:
            msg = await queue.get()
            if isinstance(msg, RejectedError):
                raise msg
            if isinstance(msg, Gap):
                previous = None
                yield {'type': 'gap', 'reason': msg.reason, 'instId': req.symbol}
                continue
            for item in rows(msg.data.get('data')):
                tick = quote(item, req.symbol)
                if previous is not None and (
                    tick == previous or epoch_ms(tick['ts']) < epoch_ms(previous['ts'])
                ):
                    continue
                previous = tick.copy()
                yield {'type': 'ticker', 'instId': req.symbol, 'data': [tick]}


async def trades(feed: Feed, req: m.WatchTrades) -> AsyncGenerator[Row]:
    recent = m.GetRecentTrades(symbol=req.symbol)
    seen: OrderedDict[str, None] = OrderedDict()
    async with feed.listen('trades:' + req.symbol) as queue:
        while True:
            msg = await queue.get()
            if isinstance(msg, RejectedError):
                raise msg
            if isinstance(msg, Gap):
                yield {'type': 'gap', 'reason': msg.reason, 'instId': req.symbol}
                continue
            for item in rows(msg.data.get('data')):
                tick = trade(
                    recent,
                    item.get('instId'),
                    item.get('tradeId'),
                    item.get('px'),
                    item.get('sz'),
                    item.get('side'),
                    item.get('ts'),
                )
                count = text(item.get('count'))
                if not re.fullmatch('[1-9][0-9]{0,15}', count):
                    raise ValueError('Invalid aggregate count')
                identifier = text(tick['tradeId'])
                if identifier in seen:
                    continue
                seen[identifier] = None
                if len(seen) > 4096:
                    seen.popitem(last=False)
                yield {
                    'type': 'trade',
                    'instId': req.symbol,
                    'data': [tick | {'count': int(count)}],
                }
