"""Wire format for public SUBSCRIBE streams with numeric confirmations."""

import json
from typing import TYPE_CHECKING

from votli.core import models as m
from votli.core.rest import invalid, row, text, unique
from votli.core.streams import Ack, Message
from votli.core.values import epoch_ms, number, positive
from votli.products.market.candles import candle, month_number, month_start, width_ms
from votli.products.market.funding import entry, report
from votli.products.market.prices import reference_price
from votli.products.market.prints import trade


if TYPE_CHECKING:
    import aiohttp

    from votli.core.values import Row


class Combined:
    control_limit = 3
    control_window = 1.0

    def __init__(self, endpoint: str):
        self.endpoint = endpoint

    def control(self, key: str, topic: str, *, subscribe: bool) -> Row:
        return self.control_many(key, (topic,), subscribe=subscribe)

    def control_many(self, key: str, topics: tuple[str, ...], *, subscribe: bool) -> Row:
        return {
            'id': int(key),
            'method': 'SUBSCRIBE' if subscribe else 'UNSUBSCRIBE',
            'params': list(topics),
        }

    def decode(self, raw: str) -> Ack | Message | None:
        data = row(json.loads(raw, object_pairs_hook=unique, parse_constant=invalid))
        if 'id' in data:
            key = data['id']
            if type(key) is not int:
                raise ValueError('Unrecognized subscription ID')
            if key == 0 and isinstance(data.get('result'), list):
                return None
            return Ack(
                str(key),
                accepted='code' not in data and 'result' in data and data['result'] is None,
            )
        return self.push(data)

    def push(self, data: Row) -> Message:
        return Message(text(data.get('stream')), row(data.get('data')), buffer_until_ready=True)

    async def ping(self, socket: aiohttp.ClientWebSocketResponse) -> None:
        # aiohttp handles protocol PING/PONG. Probe idle subscriptions separately.
        await socket.send_json({'method': 'LIST_SUBSCRIPTIONS', 'id': 0})


def update_id(value: object) -> int:
    if type(value) is not int or value < 0:
        raise ValueError('Invalid sequence or trade ID')
    return value


def aggregate(symbol: str, data: Row) -> Row:
    maker = data.get('m')
    key = update_id(data.get('a'))
    first = update_id(data.get('f'))
    last = update_id(data.get('l'))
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
    return result


def parse_trade(req: m.GetRecentTrades, item: Row) -> Row:
    maker = item.get('m')
    identifier = item.get('t')
    if type(maker) is not bool or type(identifier) is not int or identifier < 0:
        raise ValueError('Invalid spot trade')
    return trade(
        req,
        item.get('s'),
        identifier,
        item.get('p'),
        item.get('q'),
        'sell' if maker else 'buy',
        item.get('T'),
    )


Reference = m.WatchMarkPrice | m.WatchIndexPrice | m.WatchFundingRate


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


def rolling_window(data: Row) -> tuple[int, int]:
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
    return start, end


def kline(data: Row, symbol: str, interval: str, stamp: int) -> Row:
    item = row(data.get('k'))
    if item.get('s') != symbol or item.get('i') != interval or type(item.get('x')) is not bool:
        raise ValueError('Unexpected candle payload')
    start = epoch_ms(item.get('t'))
    if interval == '1M' and start != month_start(month_number(start)):
        raise ValueError('Invalid UTC month boundary')
    end = month_start(month_number(start) + 1) if interval == '1M' else start + width_ms(interval)
    if epoch_ms(item.get('T')) != end - 1 or stamp < start:
        raise ValueError('Unexpected candle window')
    result = candle([item.get(k) for k in ('t', 'o', 'h', 'l', 'c', 'v', 'q')])
    return result | {'closed': item['x']}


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
