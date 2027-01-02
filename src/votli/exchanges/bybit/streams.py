"""Bybit V5 linear perpetual feeds."""

import json
from typing import TYPE_CHECKING

from votli.core import models as m
from votli.core.errors import RejectedError
from votli.core.rest import invalid, row, rows, text, unique
from votli.core.streams import Ack, Gap, Message
from votli.core.values import epoch_ms, positive
from votli.exchanges.bybit import market
from votli.products.market.book import merge_levels, snapshot
from votli.products.market.candles import advance, candle
from votli.products.market.funding import entry, report
from votli.products.market.prices import reference_price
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
DEPTHS = (1, 50, 200, 1000)
INTERVALS = market.INTERVALS | {'1M': 'M'}
Ticker = (
    m.WatchTicker | m.WatchIndexPrice | m.WatchMarkPrice | m.WatchFundingRate | m.WatchOpenInterest
)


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


def merge_ticker(previous: Row | None, frame: Row) -> Row | None:
    data = row(frame.get('data'))
    seq = frame.get('cs')
    stamp = epoch_ms(frame.get('ts'))
    if (
        type(seq) is not int
        or seq < 0
        or frame.get('topic') != 'tickers.' + text(data.get('symbol'))
    ):
        raise ValueError('Unexpected ticker scope or sequence')
    if frame.get('type') == 'delta' and previous is not None:
        # cs is a cross sequence, not a consecutive per-symbol update ID.
        prior = previous['cs']
        if type(prior) is not int or seq < prior or stamp < epoch_ms(previous['ts']):
            raise ValueError('Out of order ticker delta')
        data = row(previous['data']) | data
    elif frame.get('type') != 'snapshot':
        raise ValueError('Expected ticker snapshot')
    current: Row = {'ts': stamp, 'cs': seq, 'data': data}
    return None if previous == current else current


def ticker_event(request: Ticker, symbol: str, state: Row) -> Row:
    item = row(state['data'])
    ts = epoch_ms(state['ts'])
    if isinstance(request, m.WatchTicker):
        return {'type': 'ticker', 'instId': symbol, 'data': [market.quote(item) | {'ts': ts}]}
    if isinstance(request, m.WatchOpenInterest):
        return {
            'type': 'open_interest',
            'instId': symbol,
            'baseUnit': symbol.removesuffix('USDT'),
            'quoteUnit': 'USDT',
            'data': [market.linear_interest(symbol, item, ts)],
        }
    if isinstance(request, m.WatchFundingRate):
        rate = entry(
            item.get('fundingRate'), item.get('nextFundingTime'), 'fundingRate', kind='current'
        )
        return report(m.GetFundingRate(symbol=symbol), [rate | {'timestamp': ts}]) | {
            'type': 'funding_rate'
        }
    if isinstance(request, m.WatchMarkPrice):
        return reference_price(m.GetMarkPrice(symbol=symbol), item.get('markPrice'), ts) | {
            'type': 'mark_price'
        }
    return reference_price(m.GetIndexPrice(symbol=symbol), item.get('indexPrice'), ts) | {
        'type': 'index_price'
    }


async def tickers(feed: Feed, req: Ticker) -> AsyncGenerator[Row]:
    targets = await topics(req.symbols, 'tickers')
    async with feed.listen(tuple(targets), fold=merge_ticker) as queue:
        while True:
            msg = await queue.get()
            if isinstance(msg, RejectedError):
                raise msg
            if isinstance(msg, Gap):
                yield msg.for_symbols(req.symbols)
                continue
            yield ticker_event(req, targets[msg.topic], msg.data)


def depth(previous: Row | None, frame: Row) -> Row:
    channel, _, key = text(frame.get('topic')).partition('.')
    limit, _, symbol = key.partition('.')
    size = int(limit)
    data = row(frame.get('data'))
    seq = data.get('u')
    if (
        channel != 'orderbook'
        or size not in DEPTHS
        or data.get('s') != symbol
        or type(seq) is not int
        or seq < 1
    ):
        raise ValueError('Invalid orderbook update')
    if frame.get('type') == 'snapshot':
        previous = {}
    elif (
        frame.get('type') != 'delta'
        or size == 1
        or not previous
        or previous.get('sequence') != seq - 1
    ):
        raise ValueError('Missing Bybit snapshot or update')
    bids = merge_levels(previous.get('bids', []), data.get('b'), size, bid=True)
    asks = merge_levels(previous.get('asks', []), data.get('a'), size, bid=False)
    if not bids or not asks or positive(bids[0][0]) >= positive(asks[0][0]):
        raise ValueError('Invalid Bybit book')
    return {'bids': bids, 'asks': asks, 'sequence': seq, 'timestamp': epoch_ms(frame.get('ts'))}


async def books(feed: Feed, req: m.WatchOrderBook) -> AsyncGenerator[Row]:
    targets = await topics(req.symbols, 'orderbook.' + str(req.limit))
    async with feed.listen(tuple(targets), fold=depth) as queue:
        while True:
            msg = await queue.get()
            if isinstance(msg, RejectedError):
                raise msg
            if isinstance(msg, Gap):
                yield msg.for_symbols(req.symbols)
                continue
            symbol = targets[msg.topic]
            view = m.GetOrderBook(symbol=symbol, limit=req.limit)
            data = msg.data
            yield snapshot(
                view, data['bids'], data['asks'], data['timestamp'], data['sequence']
            ) | {
                'type': 'book',
                'baseUnit': symbol.removesuffix('USDT'),
                'quoteUnit': 'USDT',
            }


def bar(raw: Row, interval: str) -> Row:
    closed = raw.get('confirm')
    start = epoch_ms(raw.get('start'))
    end = epoch_ms(raw.get('end'))
    if raw.get('interval') != interval or type(closed) is not bool or end <= start:
        raise ValueError('Invalid Bybit kline')
    result = candle(
        [
            start,
            raw.get('open'),
            raw.get('high'),
            raw.get('low'),
            raw.get('close'),
            raw.get('volume'),
            raw.get('turnover'),
        ]
    )
    return result | {'closed': closed, 'endTime': end}


async def candles(feed: Feed, req: m.WatchCandles) -> AsyncGenerator[Row]:
    interval = INTERVALS[req.interval]
    targets = await topics(req.symbols, 'kline.' + interval)
    latest: dict[str, Row] = {}
    async with feed.listen(tuple(targets)) as queue:
        while True:
            msg = await queue.get()
            if isinstance(msg, RejectedError):
                raise msg
            if isinstance(msg, Gap):
                latest.clear()
                yield msg.for_symbols(req.symbols)
                continue
            if msg.data.get('type') != 'snapshot':
                raise ValueError('Unexpected kline type')
            symbol = targets[msg.topic]
            for item in rows(msg.data.get('data')):
                current = bar(item, interval)
                if advance(latest, symbol, current):
                    yield {
                        'type': 'candle',
                        'instId': symbol,
                        'interval': req.interval,
                        'quoteUnit': 'USDT',
                        'baseUnit': symbol.removesuffix('USDT'),
                        'data': [current],
                    }


def liquidation(item: Row, symbol: str) -> Row:
    side = item.get('S')
    if item.get('s') != symbol or side not in ('Buy', 'Sell'):
        raise ValueError('Unexpected Bybit liquidation')
    positive(item.get('v'))
    positive(item.get('p'))
    return {
        'positionSide': 'long' if side == 'Buy' else 'short',
        'nativePositionSide': side,
        'price': item['p'],
        'priceSource': 'p',
        'priceType': 'bankruptcy',
        'quantity': item['v'],
        'timestamp': epoch_ms(item.get('T')),
    }


async def liquidations(feed: Feed, symbol: str) -> AsyncGenerator[Row]:
    await market.instrument(symbol)
    async with feed.listen('allLiquidation.' + symbol) as queue:
        while True:
            msg = await queue.get()
            if isinstance(msg, RejectedError):
                raise msg
            if isinstance(msg, Gap):
                yield msg.for_symbols((symbol,)) | {'nativeScope': 'symbol'}
                continue
            items = rows(msg.data.get('data'))
            if msg.data.get('type') != 'snapshot' or not items:
                raise ValueError('Invalid liquidation frame')
            yield {
                'type': 'liquidation',
                'nativeScope': 'symbol',
                'instId': symbol,
                'timestamp': epoch_ms(msg.data.get('ts')),
                'sampled': False,
                'data': [liquidation(item, symbol) for item in items],
            }
