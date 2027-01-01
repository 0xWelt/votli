"""Native event tickers, YES/NO bid ladders and settlement evidence."""

import time
from typing import TYPE_CHECKING, Literal

from pydantic import Field

from votli.core import models as m
from votli.core.rest import fields, row, rows, text
from votli.core.values import number, positive
from votli.prediction.kalshi.client import direction, get, page, ticker
from votli.products import prediction
from votli.products.market.book import levels


if TYPE_CHECKING:
    from votli.core.values import Row


class Page(m.Request):
    limit: int = Field(default=20, ge=1, le=1000)
    cursor: str | None = Field(default=None, min_length=1, max_length=4096)

    def query(self) -> Row:
        return {'limit': self.limit, **({'cursor': self.cursor} if self.cursor else {})}


class GetEvents(Page):
    """List regular events by status. Use the event ticker for a single event."""

    limit: int = Field(default=20, ge=1, le=200)
    state: Literal['unopened', 'open', 'closed', 'settled', 'all'] = 'open'


class GetInstruments(Page):
    """List markets with optional event ticker and multivariate filters."""

    event_id: str | None = None
    state: Literal['unopened', 'open', 'paused', 'closed', 'settled', 'all'] = 'open'
    multivariate: Literal['all', 'exclude', 'only'] = 'all'


class GetRecentTrades(Page, m.Symbol):
    """Public trades with native taker direction for a market ticker."""

    source: Literal['live', 'historical'] = 'live'


class GetResolution(prediction.GetResolution):
    """Keep determination, dispute and completed settlement separate."""

    source: Literal['live', 'historical'] = 'live'


class Instrument(prediction.Instrument):
    venue: str = 'kalshi'
    event_id: str
    exchange_index: int | None = Field(ge=0)
    market_type: Literal['binary', 'scalar']
    state: str = Field(min_length=1)
    close_time: str
    can_close_early: bool
    price_ranges: tuple[m.PriceBand, ...]
    notional_value_dollars: str
    rules_primary: str | None
    rules_secondary: str | None
    yes_sub_title: str | None
    no_sub_title: str | None
    settlement_bounds_type: str | None
    settlement_floor_dollars: str | None


def ranges(raw: object) -> tuple[m.PriceBand, ...]:
    bands = []
    for entry in rows(raw):
        band = m.PriceBand(
            minimum=number(entry.get('start')),
            maximum=positive(entry.get('end')),
            tick=positive(entry.get('step')),
        )
        if (
            band.maximum is None
            or band.minimum >= band.maximum
            or (bands and bands[-1].maximum != band.minimum)
        ):
            raise ValueError('Invalid price ranges')
        bands.append(band)
    return tuple(bands)


def instrument(item: Row) -> Instrument:
    positive(item.get('notional_value_dollars'))
    return Instrument.model_validate(
        {
            **{
                key: item.get(key)
                for key in (
                    'market_type',
                    'exchange_index',
                    'can_close_early',
                    'close_time',
                    'notional_value_dollars',
                    'rules_primary',
                    'rules_secondary',
                    'yes_sub_title',
                    'no_sub_title',
                    'settlement_bounds_type',
                    'settlement_floor_dollars',
                )
            },
            'symbol': ticker(item.get('ticker')),
            'event_id': ticker(item.get('event_ticker')),
            'question': text(item.get('title') or item.get('yes_sub_title')),
            'state': item.get('status'),
            'price_ranges': ranges(item.get('price_ranges')),
            'outcomes': (
                prediction.Outcome(id='yes', label='YES'),
                prediction.Outcome(id='no', label='NO'),
            ),
        }
    )


async def resolve(symbol: str, *, historical: bool = False) -> Row:
    path = ('/historical' if historical else '') + '/markets/' + ticker(symbol)
    data = row((await get(path)).get('market'))
    if data.get('ticker') != symbol:
        raise ValueError('Wrong market ticker')
    return data


def event(item: Row) -> Row:
    return fields(item, 'title sub_title category mutually_exclusive exchange_index') | {
        'eventId': ticker(item.get('event_ticker')),
        'series': ticker(item.get('series_ticker')),
    }


def children(raw: list[Row], expected: str | None) -> list[Row]:
    items = [instrument(item) for item in raw]
    if len({v.symbol for v in items}) != len(raw) or (
        expected and any(v.event_id != expected for v in items)
    ):
        raise ValueError('Duplicate or unrelated market')
    return [v.model_dump(mode='json', exclude={'rules_primary', 'rules_secondary'}) for v in items]


async def catalog(req: GetEvents | GetInstruments) -> Row:
    query = req.query()
    if req.state != 'all':
        query['status'] = req.state
    if isinstance(req, GetEvents):
        items, cursor = page(await get('/events', **query), 'events', req.limit, req.cursor)
        records = [event(v) for v in items]
        if len({v['eventId'] for v in records}) != len(records):
            raise ValueError('Duplicate event')
    else:
        if req.event_id is not None:
            query['event_ticker'] = ticker(req.event_id)
        if req.multivariate != 'all':
            query['mve_filter'] = req.multivariate
        items, cursor = page(await get('/markets', **query), 'markets', req.limit, req.cursor)
        records = children(items, req.event_id)
    return {'data': records, 'nextCursor': cursor}


def ladder(raw: object, limit: int) -> list[Row]:
    if not isinstance(raw, list) or any(
        not isinstance(v, list) or len(v) != 2 or not all(isinstance(s, str) for s in v)
        for v in raw
    ):
        raise ValueError('Invalid native ladder')
    return levels(raw[::-1], limit, bid=True)


async def book(req: m.GetOrderBook) -> Row:
    if req.limit > 100:
        raise ValueError('Maximum depth is 100')
    data = await get('/markets/' + ticker(req.symbol) + '/orderbook', depth=req.limit)
    result = row(data.get('orderbook_fp'))
    yes = ladder(result.get('yes_dollars'), req.limit)
    no = ladder(result.get('no_dollars'), req.limit)
    return {
        'instId': req.symbol,
        'yesBids': yes,
        'noBids': no,
        'priceUnit': 'USD',
        'quantityUnit': 'contract',
        'receivedAt': time.time_ns() // 1000000,
        **({'warning': 'One or both bid ladders are empty.'} if not yes or not no else {}),
    }


def trade(item: Row, symbol: str) -> Row:
    if item.get('ticker') != symbol:
        raise ValueError('Wrong trade market')
    positive(item.get('count_fp'))
    number(item.get('yes_price_dollars'))
    number(item.get('no_price_dollars'))
    return (
        direction(item, prefix='taker_')
        | fields(item, 'created_time count_fp yes_price_dollars no_price_dollars is_block_trade')
        | {'tradeId': text(item.get('trade_id'))}
    )


async def read(req: m.Request) -> Row:
    if isinstance(req, (GetEvents, GetInstruments)):
        return await catalog(req)
    if isinstance(req, prediction.GetEvent):
        data = await get('/events/' + ticker(req.event_id))
        result = event(row(data.get('event')))
        if result['eventId'] != req.event_id:
            raise ValueError('Mismatched event')
        return result | {'markets': children(rows(data.get('markets')), req.event_id)}
    if isinstance(req, m.GetOrderBook):
        return await book(req)
    if isinstance(req, GetRecentTrades):
        path = '/markets/trades' if req.source == 'live' else '/historical/trades'
        raw = await get(path, ticker=ticker(req.symbol), **req.query())
        items, cursor = page(raw, 'trades', req.limit, req.cursor)
        records = [trade(v, req.symbol) for v in items]
        if len({v['tradeId'] for v in records}) != len(items):
            raise ValueError('Duplicate trade')
        return {'instId': req.symbol, 'source': req.source, 'data': records, 'nextCursor': cursor}
    return await details(req)


async def details(req: m.Request) -> Row:
    if isinstance(req, m.GetInstrument):
        return instrument(await resolve(req.symbol)).model_dump(mode='json')
    if isinstance(req, GetResolution):
        item = await resolve(req.symbol, historical=req.source == 'historical')
        result = item.get('result')
        state = text(item.get('status'))
        if result not in ('yes', 'no', 'scalar', '') or (state == 'finalized' and not result):
            raise ValueError('Missing settlement direction')
        return fields(
            item,
            'settlement_value_dollars settlement_ts settlement_bounds_type settlement_floor_dollars close_time expiration_value',
        ) | {
            'instId': req.symbol,
            'state': state,
            'result': result,
            'settled': state == 'finalized',
            'source': req.source,
        }
    if isinstance(req, (m.GetTicker, m.GetOpenInterest)):
        item = await resolve(req.symbol)
        if isinstance(req, m.GetOpenInterest):
            number(item.get('open_interest_fp'))
            return {
                'instId': req.symbol,
                'openInterest': item['open_interest_fp'],
                'quantityUnit': 'contract',
            }
        quotes = 'yes_bid_dollars yes_ask_dollars no_bid_dollars no_ask_dollars last_price_dollars'
        for key in quotes.split():
            number(item.get(key))
        return fields(
            item, quotes + ' yes_bid_size_fp yes_ask_size_fp volume_fp volume_24h_fp updated_time'
        ) | {'instId': req.symbol, 'state': text(item.get('status'))}
    raise ValueError('Unknown Kalshi operation')
