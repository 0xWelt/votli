"""OKX native JSON streams. Aggregated prints retain their last trade ID."""

import json
import re
from typing import TYPE_CHECKING

from votli.core import models as m
from votli.core.errors import RejectedError, UnsupportedError
from votli.core.rest import invalid, one, row, rows, text, unique
from votli.core.streams import Ack, Gap, Message
from votli.core.values import epoch_ms, positive
from votli.exchanges.okx import market
from votli.exchanges.okx.market import current_funding, index_id
from votli.exchanges.okx.queries import summary
from votli.products.market.book import merge_levels, snapshot
from votli.products.market.candles import arrays
from votli.products.market.funding import report
from votli.products.market.prices import reference_price
from votli.products.market.prints import RecentIds, trade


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
        return self.control_many(key, (topic,), subscribe=subscribe)

    def control_many(self, key: str, topics: tuple[str, ...], *, subscribe: bool) -> Row:
        args = []
        for topic in topics:
            channel, symbol = topic.split(':')
            key_name = 'instType' if channel == 'liquidation-orders' else 'instId'
            args.append({'channel': channel, key_name: symbol})
        return {
            'id': key,
            'op': 'subscribe' if subscribe else 'unsubscribe',
            'args': args,
        }

    def decode(self, raw: str) -> Ack | Message | None:
        if raw == 'pong':
            return None
        frame = row(json.loads(raw, object_pairs_hook=unique, parse_constant=invalid))
        event = frame.get('event')
        if event == 'error':
            return Ack(text(frame.get('id')), accepted=False)
        arg = row(frame.get('arg'))
        channel = text(arg.get('channel'))
        key_name = 'instType' if channel == 'liquidation-orders' else 'instId'
        topic = channel + ':' + text(arg.get(key_name))
        if event in ('subscribe', 'unsubscribe'):
            return Ack(
                text(frame.get('id')),
                topic,
                frame.get('code', '0') == '0',
                subscribed=event == 'subscribe',
            )
        if event is not None:
            raise ValueError('Unexpected OKX frame')
        return Message(topic, frame, buffer_until_ready=True)

    async def ping(self, socket: aiohttp.ClientWebSocketResponse) -> None:
        await socket.send_str('ping')


class Candles(Public):
    endpoint = 'wss://ws.okx.com/ws/v5/business'


PUBLIC = Public()
CANDLES = Candles()
INTERVALS = market.INTERVALS | {
    '1s': '1s',
    '3m': '3m',
    '2h': '2H',
    '6h': '6Hutc',
    '12h': '12Hutc',
    '2d': '2Dutc',
    '3d': '3Dutc',
    '5d': '5Dutc',
    '1M': '1Mutc',
    '3M': '3Mutc',
}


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


def topics(channel: str, req: m.PublicWatch) -> tuple[str, ...]:
    return tuple(channel + ':' + symbol for symbol in req.symbols)


async def book(feed: Feed, req: m.WatchOrderBook) -> AsyncGenerator[Row]:
    async with feed.listen(topics('books', req), fold=depth) as queue:
        while True:
            msg = await queue.get()
            if isinstance(msg, RejectedError):
                raise msg
            if isinstance(msg, Gap):
                yield msg.for_symbols(req.symbols)
                continue
            view = m.GetOrderBook(symbol=msg.topic.split(':')[1], limit=req.limit)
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
    latest: dict[str, Row] = {}
    async with feed.listen(topics('tickers', req)) as queue:
        while True:
            msg = await queue.get()
            if isinstance(msg, RejectedError):
                raise msg
            if isinstance(msg, Gap):
                latest.clear()
                yield msg.for_symbols(req.symbols)
                continue
            symbol = msg.topic.split(':')[1]
            for item in rows(msg.data.get('data')):
                tick = quote(item, symbol)
                previous = latest.get(symbol)
                if previous is not None and (
                    tick == previous or epoch_ms(tick['ts']) < epoch_ms(previous['ts'])
                ):
                    continue
                latest[symbol] = tick.copy()
                yield {'type': 'ticker', 'instId': symbol, 'data': [tick]}


async def trades(feed: Feed, req: m.WatchTrades) -> AsyncGenerator[Row]:
    seen = {symbol: RecentIds() for symbol in req.symbols}
    async with feed.listen(topics('trades', req)) as queue:
        while True:
            msg = await queue.get()
            if isinstance(msg, RejectedError):
                raise msg
            if isinstance(msg, Gap):
                yield msg.for_symbols(req.symbols)
                continue
            symbol = msg.topic.split(':')[1]
            recent = m.GetRecentTrades(symbol=symbol)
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
                if seen[symbol].duplicate(tick):
                    continue
                yield {
                    'type': 'trade',
                    'instId': symbol,
                    'data': [tick | {'count': int(count)}],
                }


async def reference(feed: Feed, req: m.WatchMarkPrice | m.WatchIndexPrice) -> AsyncGenerator[Row]:
    index = isinstance(req, m.WatchIndexPrice)
    channel = 'index-tickers' if index else 'mark-price'
    targets = {index_id(symbol) if index else symbol: symbol for symbol in req.symbols}
    latest: dict[str, tuple[int, object]] = {}
    async with feed.listen(tuple(channel + ':' + target for target in targets)) as queue:
        while True:
            msg = await queue.get()
            if isinstance(msg, RejectedError):
                raise msg
            if isinstance(msg, Gap):
                latest.clear()
                yield msg.for_symbols(req.symbols)
                continue
            target = msg.topic.split(':')[1]
            symbol = targets[target]
            query = m.GetIndexPrice(symbol=symbol) if index else m.GetMarkPrice(symbol=symbol)
            for item in rows(msg.data.get('data')):
                if item.get('instId') != target or (not index and item.get('instType') != 'SWAP'):
                    raise ValueError('Unexpected OKX reference price scope')
                stamp = epoch_ms(item.get('ts'))
                value = item.get('idxPx' if index else 'markPx')
                event = reference_price(query, value, stamp)
                if index:
                    event['indexId'] = target
                previous = latest.get(symbol)
                if previous and (stamp < previous[0] or previous == (stamp, value)):
                    continue
                latest[symbol] = (stamp, value)
                yield event | {'type': 'index_price' if index else 'mark_price'}


def funding_update(item: Row) -> Row:
    rate = current_funding(item)
    rate['timestamp'] = epoch_ms(item.get('ts'))
    if 'settState' in item:
        state = text(item['settState'])
        if state not in ('processing', 'settled'):
            raise ValueError('Unexpected settlement state')
        rate['settlementState'] = state
    return rate


async def statistics(
    feed: Feed, req: m.WatchFundingRate | m.WatchOpenInterest
) -> AsyncGenerator[Row]:
    interest = isinstance(req, m.WatchOpenInterest)
    channel = 'open-interest' if interest else 'funding-rate'
    latest: dict[str, Row] = {}
    async with feed.listen(topics(channel, req)) as queue:
        while True:
            msg = await queue.get()
            if isinstance(msg, RejectedError):
                raise msg
            if isinstance(msg, Gap):
                latest.clear()
                yield msg.for_symbols(req.symbols)
                continue
            symbol = msg.topic.split(':')[1]
            for item in rows(msg.data.get('data')):
                if item.get('instType') != 'SWAP' or item.get('instId') != symbol:
                    raise ValueError('Unexpected OKX perpetual statistic')
                data = market.open_interest(symbol, item) if interest else funding_update(item)
                stamp = epoch_ms(data.get('timestamp'))
                fields = {key: v for key, v in data.items() if key != 'receivedAt'}
                previous = latest.get(symbol)
                if previous and (fields == previous or stamp < epoch_ms(previous['timestamp'])):
                    continue
                latest[symbol] = fields
                if interest:
                    yield {
                        'type': 'open_interest',
                        'instId': symbol,
                        'baseUnit': symbol.partition('-')[0],
                        'quoteUnit': 'USDT',
                        'data': [data],
                    }
                else:
                    yield report(m.GetFundingRate(symbol=symbol), [data]) | {'type': 'funding_rate'}


def public_stream(feed: Feed, req: m.PublicWatch) -> AsyncGenerator[Row]:
    if isinstance(req, m.WatchTrades):
        return trades(feed, req)
    if isinstance(req, (m.WatchMarkPrice, m.WatchIndexPrice)):
        return reference(feed, req)
    if isinstance(req, (m.WatchFundingRate, m.WatchOpenInterest)):
        return statistics(feed, req)
    if isinstance(req, m.WatchTicker):
        return ticker(feed, req)
    if isinstance(req, m.WatchOrderBook):
        return book(feed, req)
    raise UnsupportedError(req.operation)


async def candles(feed: Feed, req: m.WatchCandles) -> AsyncGenerator[Row]:
    channel = 'candle' + INTERVALS[req.interval]
    latest: dict[str, Row] = {}
    async with feed.listen(topics(channel, req)) as queue:
        while True:
            msg = await queue.get()
            if isinstance(msg, RejectedError):
                raise msg
            if isinstance(msg, Gap):
                latest.clear()
                yield msg.for_symbols(req.symbols)
                continue
            symbol = msg.topic.split(':')[1]
            for bar in arrays(msg.data.get('data'), quote_at=7, confirm=True):
                stamp = epoch_ms(bar['openTime'])
                previous = latest.get(symbol)
                if previous and (
                    bar == previous
                    or stamp < epoch_ms(previous['openTime'])
                    or (stamp == previous['openTime'] and previous['closed'] and not bar['closed'])
                ):
                    continue
                latest[symbol] = bar.copy()
                yield {
                    'type': 'candle',
                    'instId': symbol,
                    'interval': req.interval,
                    'quoteUnit': 'USDT',
                    'data': [bar],
                }


def liquidation(raw: Row) -> Row:
    if raw.get('side') not in ('buy', 'sell') or raw.get('posSide') not in ('net', 'short', 'long'):
        raise ValueError('Invalid liquidation side')
    positive(raw.get('bkPx'))
    positive(raw.get('sz'))
    return {
        'side': raw['side'],
        'positionSide': raw['posSide'],
        'price': raw['bkPx'],
        'priceSource': 'bkPx',
        'quantity': raw['sz'],
        'timestamp': epoch_ms(raw.get('ts')),
    }


async def liquidations(feed: Feed) -> AsyncGenerator[Row]:
    # The wire accepts only the whole SWAP family. Never pass a synthetic instId filter.
    async with feed.listen('liquidation-orders:SWAP') as queue:
        while True:
            msg = await queue.get()
            if isinstance(msg, RejectedError):
                raise msg
            if isinstance(msg, Gap):
                yield {'type': 'gap', 'nativeScope': 'SWAP', 'reason': msg.reason}
                continue
            for record in rows(msg.data.get('data')):
                symbol = text(record.get('instId'))
                if record.get('instType') != 'SWAP' or not symbol.endswith('-SWAP'):
                    raise ValueError('Unexpected liquidation instrument type')
                if not symbol.endswith('-USDT-SWAP'):
                    continue
                if (
                    not re.fullmatch('[A-Z0-9]{1,24}-USDT-SWAP', symbol)
                    or record.get('instFamily', symbol[:-5]) != symbol[:-5]
                ):
                    raise ValueError('Unexpected liquidation instrument')
                details = rows(record.get('details'))
                if not details:
                    raise ValueError('Missing liquidation orders')
                yield {
                    'type': 'liquidation',
                    'nativeScope': 'SWAP',
                    'sampled': True,
                    'instId': symbol,
                    'data': [liquidation(d) for d in details],
                }
