"""Binance USD-M native combined envelopes. Verify the stream and payload independently."""

import re
from typing import TYPE_CHECKING

from votli.core import models as m
from votli.core.errors import RejectedError, UnsupportedError
from votli.core.rest import row, text
from votli.core.streams import Gap, Message
from votli.core.values import epoch_ms, number, positive
from votli.exchanges.binance import market, streams
from votli.products.market.book import snapshot
from votli.products.market.candles import advance, candle, month_number, month_start, width_ms
from votli.products.market.funding import entry, report
from votli.products.market.prices import reference_price
from votli.products.market.prints import RecentIds, trade


if TYPE_CHECKING:
    from collections.abc import AsyncGenerator

    from votli.core.streams import Feed
    from votli.core.values import Row


class Combined(streams.Public):
    endpoint = 'wss://fstream.binance.com/market/stream'

    def push(self, data: Row) -> Message:
        return Message(text(data.get('stream')), row(data.get('data')), buffer_until_ready=True)


class PublicDepth(Combined):
    endpoint = 'wss://fstream.binance.com/public/stream'


DEPTH = PublicDepth()
MARKET = Combined()
type Reference = m.WatchMarkPrice | m.WatchIndexPrice | m.WatchFundingRate


async def contracts(symbols: tuple[str, ...]) -> None:
    entries = await market.instruments()
    for symbol in symbols:
        matches = [r for r in entries if r.get('symbol') == symbol]
        if len(matches) != 1:
            raise UnsupportedError('Unknown or ambiguous USDT contract')
        market.validate_product(symbol, matches[0])


def validate(data: Row, symbol: str, event: str) -> int:
    if (
        data.get('e') != event
        or data.get('s') != symbol
        or data.get('ps', symbol) != symbol
        or ('st' in data and (type(data['st']) is not int or data['st'] != 1))
    ):
        raise ValueError('Unexpected USD-M stream scope')
    return epoch_ms(data.get('E'))


def reference(req: Reference, symbol: str, item: Row, stamp: int) -> Row:
    if isinstance(req, m.WatchFundingRate):
        rate = entry(item.get('r'), item.get('T'), 'r', kind='latest') | {'timestamp': stamp}
        return report(m.GetFundingRate(symbol=symbol), [rate]) | {'type': 'funding_rate'}
    if isinstance(req, m.WatchIndexPrice):
        return reference_price(m.GetIndexPrice(symbol=symbol), item.get('i'), stamp) | {
            'type': 'index_price'
        }
    return reference_price(m.GetMarkPrice(symbol=symbol), item.get('p'), stamp) | {
        'type': 'mark_price'
    }


async def references(feed: Feed, req: Reference) -> AsyncGenerator[Row]:
    await contracts(req.symbols)
    channels = {symbol.lower() + '@markPrice@1s': symbol for symbol in req.symbols}
    latest: dict[str, int] = {}
    async with feed.listen(tuple(channels)) as queue:
        while True:
            msg = await queue.get()
            if isinstance(msg, RejectedError):
                raise msg
            if isinstance(msg, Gap):
                latest.clear()
                yield msg.for_symbols(req.symbols)
                continue
            symbol = channels[msg.topic]
            stamp = validate(msg.data, symbol, 'markPriceUpdate')
            if stamp <= latest.get(symbol, 0):
                continue
            latest[symbol] = stamp
            yield reference(req, symbol, msg.data, stamp)


def aggregate(symbol: str, data: Row) -> Row:
    validate(data, symbol, 'aggTrade')
    maker = data.get('m')
    key = streams.update_id(data.get('a'))
    first = streams.update_id(data.get('f'))
    last = streams.update_id(data.get('l'))
    if type(maker) is not bool or first > last:
        raise ValueError('Invalid native aggregate')
    result = trade(
        m.GetRecentTrades(symbol=symbol),
        symbol,
        key,
        data.get('p'),
        data.get('q'),
        'sell' if maker else 'buy',
        data.get('T'),
    )
    result.update(aggregation='aggTrade', firstTradeId=str(first), lastTradeId=str(last))
    if 'nq' in data:
        if number(data['nq']) > number(data['q']):
            raise ValueError('Invalid quantity without RPI orders')
        result['quantityExcludingRpi'] = data['nq']
    return result


async def trades(feed: Feed, req: m.WatchTrades) -> AsyncGenerator[Row]:
    await contracts(req.symbols)
    channels = {symbol.lower() + '@aggTrade': symbol for symbol in req.symbols}
    seen = {symbol: RecentIds() for symbol in req.symbols}
    async with feed.listen(tuple(channels)) as queue:
        while True:
            msg = await queue.get()
            if isinstance(msg, RejectedError):
                raise msg
            if isinstance(msg, Gap):
                yield msg.for_symbols(req.symbols)
                continue
            symbol = channels[msg.topic]
            item = aggregate(symbol, msg.data)
            if not seen[symbol].duplicate(item):
                yield {
                    'type': 'trade',
                    'instId': symbol,
                    'baseUnit': symbol[:-4],
                    'quoteUnit': 'USDT',
                    'data': [item],
                }


def rolling_ticker(symbol: str, data: Row) -> Row:
    stamp = validate(data, symbol, '24hrTicker')
    last = positive(data.get('c'))
    high = positive(data.get('h'))
    low = positive(data.get('l'))
    opening = positive(data.get('o'))
    if not (low <= opening <= high and low <= last <= high):
        raise ValueError('Invalid rolling price range')
    number(data.get('q'))
    number(data.get('v'))
    start = epoch_ms(data.get('O'))
    end = epoch_ms(data.get('C'))
    if start >= end:
        raise ValueError('Invalid ticker window')
    return {
        'last': data['c'],
        'ts': str(stamp),
        'open24h': data['o'],
        'low24h': data['l'],
        'high24h': data['h'],
        'volume24h': data['v'],
        'quoteVolume24h': data['q'],
        'openTime': start,
        'closeTime': end,
    }


async def ticker(feed: Feed, req: m.WatchTicker) -> AsyncGenerator[Row]:
    await contracts(req.symbols)
    channels = {symbol.lower() + '@ticker': symbol for symbol in req.symbols}
    latest: dict[str, Row] = {}
    async with feed.listen(tuple(channels)) as queue:
        while True:
            msg = await queue.get()
            if isinstance(msg, RejectedError):
                raise msg
            if isinstance(msg, Gap):
                latest.clear()
                yield msg.for_symbols(req.symbols)
                continue
            symbol = channels[msg.topic]
            item = rolling_ticker(symbol, msg.data)
            previous = latest.get(symbol)
            if previous and (item == previous or epoch_ms(item['ts']) < epoch_ms(previous['ts'])):
                continue
            latest[symbol] = item.copy()
            yield {
                'type': 'ticker',
                'instId': symbol,
                'data': [item],
                'baseUnit': symbol[:-4],
                'quoteUnit': 'USDT',
            }


async def book(feed: Feed, req: m.WatchOrderBook) -> AsyncGenerator[Row]:
    await contracts(req.symbols)
    channels = {s.lower() + f'@depth{req.limit}@100ms': s for s in req.symbols}
    latest: dict[str, int] = {}
    async with feed.listen(tuple(channels)) as queue:
        while True:
            msg = await queue.get()
            if isinstance(msg, RejectedError):
                raise msg
            if isinstance(msg, Gap):
                latest.clear()
                yield msg.for_symbols(req.symbols)
                continue
            symbol = channels[msg.topic]
            frame = msg.data
            stamp = validate(frame, symbol, 'depthUpdate')
            last = streams.update_id(frame.get('u'))
            if streams.update_id(frame.get('U')) > last:
                raise ValueError('Reversed update range')
            if last <= latest.get(symbol, -1):
                continue
            data = snapshot(
                m.GetOrderBook(symbol=symbol, limit=req.limit),
                frame.get('b'),
                frame.get('a'),
                stamp,
                last,
            )
            if 'warning' in data:
                raise ValueError('Unusable partial book')
            prior = streams.update_id(frame.get('pu'))
            if symbol in latest and prior != latest[symbol]:
                yield {'type': 'gap', 'reason': 'sequence', 'instId': symbol}
            # Partial depth streams supply complete top levels on every frame.
            latest[symbol] = last
            yield data | {'type': 'book', 'baseUnit': symbol[:-4], 'quoteUnit': 'USDT'}


def native_bar(data: Row, symbol: str, interval: str) -> Row:
    stamp = validate(data, symbol, 'kline')
    item = row(data.get('k'))
    if item.get('s') != symbol or item.get('i') != interval or type(item.get('x')) is not bool:
        raise ValueError('Unexpected Binance candle')
    start = epoch_ms(item.get('t'))
    if interval == '1M' and start != month_start(month_number(start)):
        raise ValueError('Invalid UTC month boundary')
    end = month_start(month_number(start) + 1) if interval == '1M' else start + width_ms(interval)
    if epoch_ms(item.get('T')) != end - 1 or stamp < start:
        raise ValueError('Unexpected Binance candle window')
    result = candle([item.get(k) for k in ('t', 'o', 'h', 'l', 'c', 'v', 'q')])
    return result | {'closed': item['x']}


async def candles(feed: Feed, req: m.WatchCandles) -> AsyncGenerator[Row]:
    await contracts(req.symbols)
    channels = {s.lower() + '@kline_' + req.interval: s for s in req.symbols}
    latest: dict[str, Row] = {}
    stamps: dict[str, int] = {}
    async with feed.listen(tuple(channels)) as queue:
        while True:
            msg = await queue.get()
            if isinstance(msg, RejectedError):
                raise msg
            if isinstance(msg, Gap):
                latest.clear()
                stamps.clear()
                yield msg.for_symbols(req.symbols)
                continue
            symbol = channels[msg.topic]
            data = native_bar(msg.data, symbol, req.interval)
            stamp = epoch_ms(msg.data['E'])
            if stamp < stamps.get(symbol, 0):
                continue
            stamps[symbol] = stamp
            if not advance(latest, symbol, data):
                continue
            yield {
                'type': 'candle',
                'interval': req.interval,
                'instId': symbol,
                'baseUnit': symbol[:-4],
                'quoteUnit': 'USDT',
                'data': [data],
            }


def market_stream(feed: Feed, req: m.PublicWatch | m.WatchLiquidations) -> AsyncGenerator[Row]:
    if isinstance(req, m.WatchLiquidations):
        return liquidations(feed, req)
    if isinstance(req, m.WatchCandles):
        return candles(feed, req)
    if isinstance(req, m.WatchTicker):
        return ticker(feed, req)
    if isinstance(req, m.WatchTrades):
        return trades(feed, req)
    if isinstance(req, (m.WatchMarkPrice, m.WatchIndexPrice, m.WatchFundingRate)):
        return references(feed, req)
    raise UnsupportedError(req.operation)


def forced_order(order: Row) -> Row:
    side = order.get('S')
    size = positive(order.get('q'))
    cumulative = number(order.get('z'))
    if side not in ('BUY', 'SELL') or not number(order.get('l')) <= cumulative <= size:
        raise ValueError('Invalid liquidation side or quantity')
    positive(order.get('p'))
    if cumulative:
        positive(order.get('ap'))
    return {
        'side': text(side).lower(),
        'price': order['p'],
        'priceSource': 'p',
        'quantity': order['q'],
        'lastFillQuantity': order['l'],
        'filledQuantity': order['z'],
        **({'averagePrice': order['ap']} if cumulative else {}),
        'state': text(order.get('X')),
        'timestamp': epoch_ms(order.get('T')),
    }


async def liquidations(feed: Feed, req: m.WatchLiquidations) -> AsyncGenerator[Row]:
    if isinstance(req.symbol, tuple):
        raise UnsupportedError('Expected one contract or all USDT contracts')
    if req.symbol is not None:
        await contracts((req.symbol,))
    topic = req.symbol.lower() + '@forceOrder' if req.symbol else '!forceOrder@arr'
    scope = 'symbol' if req.symbol else 'all'
    async with feed.listen(topic) as queue:
        while True:
            msg = await queue.get()
            if isinstance(msg, RejectedError):
                raise msg
            if isinstance(msg, Gap):
                yield {
                    'type': 'gap',
                    'nativeScope': scope,
                    'reason': msg.reason,
                    'instId': req.symbol,
                }
                continue
            if msg.data.get('e') != 'forceOrder':
                raise ValueError('Unexpected forced order stream')
            order = row(msg.data.get('o'))
            symbol = text(order.get('s'))
            if req.symbol is not None and symbol != req.symbol:
                raise ValueError('Wrong liquidation symbol')
            if not re.fullmatch(r'[A-Z0-9\u3400-\u9fff]{1,24}USDT', symbol):
                continue
            if (
                order.get('ps', symbol) != symbol
                or type(order.get('st')) is not int
                or order['st'] != 1
            ):
                raise ValueError('Unexpected perpetual family')
            yield {
                'type': 'liquidation',
                'instId': symbol,
                'nativeScope': scope,
                'sampled': True,
                'timestamp': epoch_ms(msg.data.get('E')),
                'data': [forced_order(order)],
            }
