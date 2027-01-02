"""Gate v4 USDT perpetual market data with decimal contracts."""

import json
import time
from decimal import Decimal
from typing import TYPE_CHECKING

from votli.core import models as m
from votli.core.errors import RejectedError, UnsupportedError
from votli.core.rest import decimal_string, fields, invalid, row, rows, text, unique
from votli.core.streams import Ack, Gap, Message
from votli.core.values import epoch_ms, positive
from votli.exchanges.gate import market
from votli.exchanges.gate.client import DECIMAL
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


TRADES = 'futures.trades'
BOOK = 'futures.obu'
CANDLES = 'futures.candlesticks'
STATS = 'futures.contract_stats'
LIQ = 'futures.public_liquidates'
INTERVALS = ('10s', '1m', '5m', '15m', '30m', '1h', '4h', '8h', '1d', '7d')
DEPTHS = (50, 400)
TICKERS = 'futures.tickers'
Ticker = m.WatchTicker | m.WatchIndexPrice | m.WatchMarkPrice | m.WatchFundingRate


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
        if channel == CANDLES:
            interval, symbol = one_topic(payload).split('_', 1)
            payload = [interval, symbol]
        elif channel == STATS:
            payload = [one_topic(payload), '5m']
        return {
            'id': int(key),
            'time': int(time.time()),
            'channel': channel,
            'event': 'subscribe' if subscribe else 'unsubscribe',
            'payload': payload,
        }

    def decode(self, raw: str) -> Ack | tuple[Message, ...] | None:
        frame = row(
            json.loads(raw, object_pairs_hook=unique, parse_constant=invalid, parse_float=Decimal)
        )
        if frame.get('error'):
            raise RejectedError('Gate subscription failed')
        channel = text(frame.get('channel'))
        if channel == 'futures.pong':
            return None
        if channel not in (TRADES, TICKERS, BOOK, CANDLES, STATS, LIQ):
            raise RejectedError('Unknown Gate channel')
        op = frame.get('event')
        if op in ('subscribe', 'unsubscribe'):
            payload = frame.get('payload')
            key = frame.get('id')
            if type(key) is not int or not isinstance(payload, list) or not payload:
                raise RejectedError('Invalid Gate acknowledgement')
            return Ack(
                str(key),
                topics=confirmed(channel, payload),
                accepted=row(frame.get('result')).get('status') == 'success',
                subscribed=op == 'subscribe',
            )
        if channel == BOOK and op in (None, 'update'):
            item = row(frame.get('result'))
            return (Message(BOOK + ':' + text(item.get('s')), item, buffer_until_ready=True),)
        if op != 'update':
            raise RejectedError('Unexpected Gate event')
        stamp = epoch_ms(frame.get('time_ms'))
        result = frame.get('result')
        items = [row(result)] if channel == STATS and isinstance(result, dict) else rows(result)
        if channel == LIQ:
            return (liquidation_message(items, stamp),)
        return tuple(
            Message(
                channel + ':' + text(item.get('n' if channel == CANDLES else 'contract')),
                {'item': item, 'ts': stamp},
                buffer_until_ready=True,
            )
            for item in items
        )

    async def ping(self, socket: aiohttp.ClientWebSocketResponse) -> None:
        await socket.send_json({'channel': 'futures.ping', 'time': int(time.time())})


PUBLIC = Public()


def confirmed(channel: str, payload: list[object]) -> tuple[str, ...]:
    if channel == CANDLES:
        if len(payload) != 2:
            raise RejectedError('Expected Gate candle parameters')
        return (channel + ':' + text(payload[0]) + '_' + text(payload[1]),)
    if channel == STATS:
        if len(payload) != 2 or payload[1] != '5m':
            raise RejectedError('Expected Gate 5m statistics')
        return (channel + ':' + text(payload[0]),)
    return tuple(channel + ':' + text(s) for s in payload)


def one_topic(payload: list[str]) -> str:
    if len(payload) != 1:
        raise UnsupportedError('One Gate channel target required')
    return payload[0]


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


def ticker_event(req: Ticker, symbol: str, item: Row, stamp: int) -> Row:
    if isinstance(req, m.WatchTicker):
        positive(item.get('last'))
        positive(item.get('mark_price'))
        tick = fields(item, 'contract index_price funding_rate volume_24h high_24h low_24h') | {
            'lastPrice': item['last'],
            'markPrice': item['mark_price'],
            'ts': stamp,
        }
        return {'type': 'ticker', 'instId': symbol, 'data': [tick]}
    if isinstance(req, m.WatchFundingRate):
        # The live ticker may include funding_next_apply in seconds. Never guess a schedule.
        if item.get('funding_next_apply') in (None, ''):
            raise UnsupportedError(
                'Gate ticker lacks next funding time', capability='next_funding_time'
            )
        rate = entry(
            item.get('funding_rate'),
            str(item['funding_next_apply']) + '000',
            'funding_rate',
            kind='current',
        )
        return report(m.GetFundingRate(symbol=symbol), [rate | {'timestamp': stamp}]) | {
            'type': 'funding_rate'
        }
    if isinstance(req, m.WatchMarkPrice):
        return reference_price(m.GetMarkPrice(symbol=symbol), item.get('mark_price'), stamp) | {
            'type': 'mark_price'
        }
    return reference_price(m.GetIndexPrice(symbol=symbol), item.get('index_price'), stamp) | {
        'type': 'index_price'
    }


async def tickers(feed: Feed, req: Ticker) -> AsyncGenerator[Row]:
    mapping = await topics(req.symbols, TICKERS)
    latest: dict[str, tuple[int, Row]] = {}
    async with feed.listen(tuple(mapping)) as queue:
        while True:
            msg = await queue.get()
            if isinstance(msg, RejectedError):
                raise msg
            if isinstance(msg, Gap):
                latest.clear()
                yield msg.for_symbols(req.symbols)
                continue
            symbol = mapping[msg.topic]
            item = row(msg.data['item'])
            stamp = epoch_ms(item.get('t'))
            prev = latest.get(symbol)
            if prev and (stamp < prev[0] or item == prev[1]):
                continue
            latest[symbol] = (stamp, item)
            yield ticker_event(req, symbol, item, stamp)


def depth(previous: Row | None, item: Row) -> Row | None:
    prefix, symbol, level = text(item.get('s')).split('.')
    limit = int(level)
    market.normalize(symbol)
    end = item.get('u')
    full = item.get('full', False)
    if (
        prefix != 'ob'
        or limit not in DEPTHS
        or type(end) is not int
        or end < 0
        or type(full) is not bool
    ):
        raise ValueError('Invalid Gate book')
    if full:
        previous = {}
    else:
        start = item.get('U')
        if not previous or type(start) is not int or not 0 <= start <= end:
            raise ValueError('Missing Gate snapshot or update range')
        prior = previous['sequence']
        assert isinstance(prior, int)
        if end <= prior:
            return None
        if start > prior + 1:
            raise ValueError('Missing Gate updates')
    bids = merge_levels(previous.get('bids', []), item.get('b', []), limit, bid=True)
    asks = merge_levels(previous.get('asks', []), item.get('a', []), limit, bid=False)
    if not bids or not asks or positive(bids[0][0]) >= positive(asks[0][0]):
        raise ValueError('Invalid Gate depth levels')
    return {'bids': bids, 'asks': asks, 'timestamp': epoch_ms(item.get('t')), 'sequence': end}


async def books(feed: Feed, req: m.WatchOrderBook) -> AsyncGenerator[Row]:
    for symbol in req.symbols:
        await market.instrument(symbol)
    mapping = {f'{BOOK}:ob.{s}.{req.limit}': s for s in req.symbols}
    async with feed.listen(tuple(mapping), fold=depth) as queue:
        while True:
            msg = await queue.get()
            if isinstance(msg, RejectedError):
                raise msg
            if isinstance(msg, Gap):
                yield msg.for_symbols(req.symbols)
                continue
            symbol = mapping[msg.topic]
            data = msg.data
            view = m.GetOrderBook(symbol=symbol, limit=req.limit)
            yield snapshot(
                view, data['bids'], data['asks'], data['timestamp'], data['sequence']
            ) | {
                'type': 'book',
                'baseUnit': symbol.removesuffix('_USDT'),
                'quoteUnit': 'USDT',
            }


def bar(item: Row) -> Row:
    closed = item.get('w')
    if closed is not None and type(closed) is not bool:
        raise ValueError('Invalid Gate candle confirmation')
    return candle(
        [
            str(item.get('t')) + '000',
            item.get('o'),
            item.get('h'),
            item.get('l'),
            item.get('c'),
            item.get('v'),
            item.get('a'),
        ]
    ) | {'closed': closed}


async def candles(feed: Feed, req: m.WatchCandles) -> AsyncGenerator[Row]:
    (symbol,) = req.symbols
    await market.instrument(symbol)
    topic = f'{CANDLES}:{req.interval}_{symbol}'
    latest: dict[str, Row] = {}
    async with feed.listen(topic) as queue:
        while True:
            msg = await queue.get()
            if isinstance(msg, RejectedError):
                raise msg
            if isinstance(msg, Gap):
                latest.clear()
                yield msg.for_symbols(req.symbols)
                continue
            current = bar(row(msg.data.get('item')))
            if advance(latest, symbol, current):
                yield {
                    'type': 'candle',
                    'instId': symbol,
                    'interval': req.interval,
                    'quoteUnit': 'USDT',
                    'data': [current],
                }


async def interest(feed: Feed, req: m.WatchOpenInterest) -> AsyncGenerator[Row]:
    (symbol,) = req.symbols
    await market.instrument(symbol)
    last: Row | None = None
    async with feed.listen(STATS + ':' + symbol) as queue:
        while True:
            msg = await queue.get()
            if isinstance(msg, RejectedError):
                raise msg
            if isinstance(msg, Gap):
                last = None
                yield msg.for_symbols(req.symbols)
                continue
            item = row(msg.data['item'])
            if item.get('interval', '5m') != '5m':
                raise ValueError('Unexpected Gate stats interval')
            result = market.interest_sample(symbol, item)
            stamp = epoch_ms(result['timestamp'])
            sample = {k: v for k, v in result.items() if k != 'receivedAt'}
            if last and (stamp < epoch_ms(last['timestamp']) or sample == last):
                continue
            last = sample
            yield {
                'type': 'open_interest',
                'instId': symbol,
                'baseUnit': symbol.removesuffix('_USDT'),
                'quoteUnit': 'USDT',
                'pushedAt': msg.data['ts'],
                'data': [result],
            }


def liquidation_message(items: list[Row], stamp: int) -> Message:
    if not items:
        raise RejectedError('Missing Gate liquidation rows')
    symbol = text(items[0].get('contract'))
    if any(r.get('contract') != symbol for r in items):
        raise RejectedError('Mixed liquidation contracts')
    return Message(LIQ + ':' + symbol, {'orders': items, 'ts': stamp}, buffer_until_ready=True)


def liquidation(item: Row) -> Row:
    price = decimal_string(item.get('price'))
    positive(price)
    size = text(item.get('size'))
    positive(size.removeprefix('-'))
    return {
        'price': price,
        'priceSource': 'price',
        'priceType': 'order',
        'signedQuantity': size,
        'timestamp': epoch_ms(item.get('time')),
    }


async def liquidations(feed: Feed, req: m.WatchLiquidations) -> AsyncGenerator[Row]:
    mapping = await topics(req.symbols, LIQ)
    async with feed.listen(tuple(mapping)) as queue:
        while True:
            msg = await queue.get()
            if isinstance(msg, RejectedError):
                raise msg
            if isinstance(msg, Gap):
                yield msg.for_symbols(req.symbols) | {'nativeScope': 'symbols'}
                continue
            yield {
                'type': 'liquidation',
                'instId': mapping[msg.topic],
                'nativeScope': 'symbols',
                'sampled': False,
                'timestamp': msg.data['ts'],
                'data': [liquidation(item) for item in rows(msg.data['orders'])],
            }


def public_stream(feed: Feed, req: m.PublicWatch | m.WatchLiquidations) -> AsyncGenerator[Row]:
    if isinstance(req, m.WatchLiquidations):
        return liquidations(feed, req)
    if isinstance(req, m.WatchTrades):
        return trades(feed, req)
    if isinstance(req, Ticker):
        return tickers(feed, req)
    if isinstance(req, m.WatchOrderBook):
        return books(feed, req)
    if isinstance(req, m.WatchCandles):
        return candles(feed, req)
    if isinstance(req, m.WatchOpenInterest):
        return interest(feed, req)
    raise UnsupportedError(req.operation)
