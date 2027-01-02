"""Polymarket market channel scoped to the selected condition and outcome."""

import json
from typing import TYPE_CHECKING

from votli.core import models as m
from votli.core.errors import RejectedError, UnsupportedError
from votli.core.rest import invalid, row, rows, text, unique
from votli.core.streams import Gap, Initial, Message, Transient
from votli.core.values import epoch_ms, number, positive
from votli.exchanges.polymarket import market
from votli.exchanges.polymarket.client import asset_id, condition
from votli.products.market.book import merge_levels, snapshot


if TYPE_CHECKING:
    from collections.abc import AsyncGenerator

    import aiohttp

    from votli.core.streams import Feed
    from votli.core.values import Row


class WatchOrderBook(m.WatchOrderBook):
    """Watch the CLOB book for one Gamma market and exact outcome ID. Limit is output depth."""

    outcome: str


class WatchTrades(m.WatchTrades):
    """Receive last_trade_price for an exact outcome. No historical or personal fills."""

    outcome: str


class WatchTicker(m.WatchTicker):
    """Watch native best_bid_ask events for one outcome, without a last trade."""

    outcome: str


def topic(message: Row, asset: object) -> str:
    return condition(message.get('market')) + ':' + asset_id(asset)


def messages(event: Row) -> list[Message]:
    kind = text(event.get('event_type'))
    if kind == 'book':
        return [Initial(topic(event, event.get('asset_id')), event)]
    if kind in ('last_trade_price', 'best_bid_ask'):
        return [Transient(topic(event, event.get('asset_id')), event)]
    if kind == 'price_change':
        return [
            Message(
                topic(event, change.get('asset_id')), change | {'timestamp': event.get('timestamp')}
            )
            for change in rows(event.get('price_changes'))
        ]
    return []


class Public:
    endpoint = 'wss://ws-subscriptions-clob.polymarket.com/ws/market'
    control_limit = 5
    control_window = 1.0
    ping_interval = 9.0
    silent_unsubscribe = True

    def control(self, key: str, topic: str, *, subscribe: bool) -> Row:
        payload: Row = {'assets_ids': [asset_id(topic.split(':')[1])]}
        if key == '1' and subscribe:
            return payload | {
                'type': 'market',
                'initial_dump': True,
                'custom_feature_enabled': True,
            }
        payload['operation'] = 'subscribe' if subscribe else 'unsubscribe'
        if subscribe:
            payload['custom_feature_enabled'] = True
        return payload

    async def ping(self, socket: aiohttp.ClientWebSocketResponse) -> None:
        await socket.send_str('PING')

    def pong(self, raw: str, /) -> bool:
        return raw == 'PONG'

    def decode(self, raw: str) -> tuple[Message, ...]:
        if raw == 'INVALID OPERATION':
            raise RejectedError('Polymarket subscription rejected')
        payload = json.loads(raw, object_pairs_hook=unique, parse_constant=invalid)
        items = rows(payload) if isinstance(payload, list) else [row(payload)]
        return tuple(message for item in items for message in messages(item))


PUBLIC = Public()


def sequence(data: Row) -> tuple[str | None, int | None]:
    epoch = data.get('epoch')
    seq = data.get('seq')
    if epoch is None and seq is None:
        return None, None
    if type(seq) is not int or seq < 0:
        raise ValueError('Invalid Polymarket sequence')
    return text(epoch), seq


def update(old: Row | None, data: Row) -> Row | None:
    stamp = epoch_ms(data.get('timestamp'))
    epoch, seq = sequence(data)
    if data.get('event_type') == 'book':
        if old is not None:
            prior_epoch, prior = sequence(old)
            if prior_epoch == epoch and prior is not None and seq is not None and seq < prior:
                return None
        return {
            'bids': market.side(data.get('bids'), None, bid=True),
            'asks': market.side(data.get('asks'), None, bid=False),
            'version': data.get('version', 'v1'),
            'epoch': epoch,
            'seq': seq,
            'timestamp': stamp,
        }
    if old is None or seq is None:
        raise ValueError('Missing Polymarket sequence or snapshot')
    prior_epoch, prior = sequence(old)
    if prior is not None:
        if prior_epoch != epoch or seq > prior + 1:
            raise ValueError('Polymarket stream gap')
        if seq <= prior:
            return None
    side = data.get('side')
    price = text(data.get('price'))
    if side not in ('BUY', 'SELL') or positive(price) >= 1:
        raise ValueError('Invalid outcome level')
    bid = side == 'BUY'
    name = 'bids' if bid else 'asks'
    previous = old[name]
    if not isinstance(previous, list):
        raise TypeError('Missing outcome levels')
    levels = merge_levels(previous, [[price, data.get('size')]], len(previous) + 1, bid=bid)
    return old | {name: levels, 'epoch': epoch, 'seq': seq, 'timestamp': stamp}


async def resolve(symbol: str, outcome: str) -> market.Instrument:
    asset_id(outcome)
    spec = await market.resolve(symbol)
    spec.select(outcome)
    if spec.closed or not spec.active or spec.enable_order_book is not True:
        raise UnsupportedError('No active order book', capability='market')
    return spec


async def books(feed: Feed, req: WatchOrderBook) -> AsyncGenerator[Row]:
    (symbol,) = req.symbols
    spec = await resolve(symbol, req.outcome)
    read = m.GetOrderBook(symbol=symbol, limit=req.limit)
    async with feed.listen(spec.condition_id + ':' + req.outcome, fold=update) as queue:
        while True:
            msg = await queue.get()
            if isinstance(msg, RejectedError):
                raise msg
            if isinstance(msg, Gap):
                yield msg.for_symbols(req.symbols) | {'outcome': req.outcome}
                continue
            if isinstance(msg, Transient):
                continue
            view = msg.data
            if view['version'] != spec.version:
                raise RejectedError('Unexpected outcome book version')
            bids, asks = view['bids'], view['asks']
            if not isinstance(bids, list) or not isinstance(asks, list):
                raise RejectedError('Missing outcome book')
            yield snapshot(
                read, bids[: req.limit], asks[: req.limit], view['timestamp'], view['seq']
            ) | {
                'type': 'book',
                'outcome': req.outcome,
                'conditionId': spec.condition_id,
                'version': spec.version,
                'epoch': view['epoch'],
                'quantityUnit': 'share',
            }


def trade(data: Row) -> Row:
    side = data.get('side')
    if side not in ('BUY', 'SELL') or number(data.get('price')) > 1:
        raise RejectedError('Invalid outcome trade')
    positive(data.get('size'))
    tx = data.get('transaction_hash')
    return {
        'side': side,
        'price': data['price'],
        'quantity': data['size'],
        'timestamp': epoch_ms(data.get('timestamp')),
        'transactionHash': text(tx) if tx not in (None, '') else None,
        'tradeId': None,
    }


def quote(data: Row) -> Row:
    bid = number(data.get('best_bid'))
    ask = number(data.get('best_ask'))
    if ask > 1 or bid > ask or number(data.get('spread')) != ask - bid:
        raise RejectedError('Invalid Polymarket spread')
    return {
        'bid': data['best_bid'],
        'ask': data['best_ask'],
        'spread': data['spread'],
        'timestamp': epoch_ms(data.get('timestamp')),
    }


async def events(feed: Feed, req: WatchTrades | WatchTicker) -> AsyncGenerator[Row]:
    ticker = isinstance(req, WatchTicker)
    kind = 'best_bid_ask' if ticker else 'last_trade_price'
    (symbol,) = req.symbols
    spec = await resolve(symbol, req.outcome)
    async with feed.listen(spec.condition_id + ':' + req.outcome, fold=update) as queue:
        while True:
            msg = await queue.get()
            if isinstance(msg, RejectedError):
                raise msg
            if isinstance(msg, Gap):
                yield msg.for_symbols(req.symbols) | {'outcome': req.outcome}
                continue
            if not isinstance(msg, Transient):
                if msg.data['version'] != spec.version:
                    raise RejectedError('Unexpected outcome book version')
                continue
            if msg.data.get('event_type') == kind:
                yield {
                    'type': 'ticker' if ticker else 'trade',
                    'instId': symbol,
                    'outcome': req.outcome,
                    'conditionId': spec.condition_id,
                    'version': spec.version,
                    **({} if ticker else {'quantityUnit': 'share'}),
                    'nativeEvent': kind,
                    'data': [quote(msg.data) if ticker else trade(msg.data)],
                }
