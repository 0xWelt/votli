"""Resolve native outcome IDs by market version before any CLOB lookup."""

from typing import TYPE_CHECKING, Literal

from pydantic import Field

from votli.core import models as m
from votli.core.rest import decode, fields, rows, text
from votli.core.values import number
from votli.exchanges.polymarket.client import CLOB, GAMMA, asset_id, condition, gamma_id, get
from votli.products import prediction
from votli.products.market.book import decimal_text, levels, snapshot


if TYPE_CHECKING:
    from votli.core.values import Row


class Page(m.Request):
    limit: int = Field(default=20, ge=1, le=100)
    cursor: str | None = Field(default=None, min_length=1, max_length=4096)
    state: Literal['open', 'closed', 'all'] = 'open'


class GetEvents(Page):
    """List one page of events with native market IDs."""


class GetInstruments(Page):
    """List one page of Gamma markets with version-specific outcome IDs."""


class GetOrderBook(m.GetOrderBook):
    """Read the CLOB book for one market and its exact decimal outcome ID."""

    outcome: str


class GetTicker(m.GetTicker):
    """Read the top of book and native last trade for this outcome ID."""

    outcome: str


class Instrument(prediction.Instrument):
    venue: str = 'polymarket'
    condition_id: str
    version: Literal['v1', 'v2']
    active: bool
    closed: bool
    accepting_orders: bool | None
    enable_order_book: bool | None
    neg_risk: bool | None
    end_date: str | None
    resolution: str | None
    rules: str | None
    resolution_source: str | None
    tick: str | None
    minimum: str | None


def array(raw: object) -> list[str]:
    decoded = decode(text(raw).encode())
    if not isinstance(decoded, list) or not decoded:
        raise ValueError('Expected encoded outcome list')
    return [text(v) for v in decoded]


def instrument(data: Row) -> Instrument:
    version = data.get('version')
    if version == 'v1':
        ids = array(data.get('clobTokenIds'))
        state = data.get('umaResolutionStatus')
    elif version == 'v2' and isinstance(positions := data.get('positionIds'), list):
        ids = [text(v) for v in positions]
        state = data.get('resolutionStatus')
    else:
        raise ValueError('Unknown or incomplete Polymarket protocol')
    labels = array(data.get('outcomes'))
    if len(ids) < 2 or len(set(ids)) != len(ids) or len(set(labels)) != len(labels):
        raise ValueError('Missing or ambiguous outcomes')
    prices = array(data['outcomePrices']) if data.get('outcomePrices') else []
    if prices and (len(prices) != len(ids) or any(number(p) > 1 for p in prices)):
        raise ValueError('Invalid outcome prices')
    outcomes = tuple(
        prediction.Outcome(id=asset_id(key), label=label, price=prices[i] if prices else None)
        for i, (key, label) in enumerate(zip(ids, labels, strict=True))
    )
    return Instrument.model_validate(
        {
            'symbol': gamma_id(data.get('id')),
            'condition_id': condition(data.get('conditionId')),
            'question': data.get('question'),
            'outcomes': outcomes,
            'version': version,
            'active': data.get('active'),
            'closed': data.get('closed'),
            'resolution': state,
            'rules': data.get('description'),
            'resolution_source': data.get('resolutionSource'),
            'end_date': data.get('endDate'),
            'accepting_orders': data.get('acceptingOrders'),
            'enable_order_book': data.get('enableOrderBook'),
            'neg_risk': data.get('negRisk'),
            'tick': decimal_text(v)
            if (v := data.get('orderPriceMinTickSize')) is not None
            else None,
            'minimum': decimal_text(v) if (v := data.get('orderMinSize')) is not None else None,
        }
    )


async def resolve(symbol: str) -> Instrument:
    result = instrument(await get(GAMMA, '/markets/' + gamma_id(symbol)))
    if result.symbol != symbol:
        raise ValueError('Mismatched market ID')
    return result


def summary(data: Row) -> Row:
    try:
        return instrument(data).model_dump(mode='json', exclude={'rules'})
    except ValueError:
        return {
            'symbol': gamma_id(data.get('id')),
            'warning': 'Incomplete or ambiguous native outcome mapping.',
        }


def event(data: Row, *, detailed: bool) -> Row:
    children = rows(data.get('markets'))
    ids = [gamma_id(r.get('id')) for r in children]
    if len(set(ids)) != len(ids):
        raise ValueError('Duplicate event market')
    return fields(data, 'slug closed active startDate endDate') | {
        'eventId': gamma_id(data.get('id')),
        'title': text(data.get('title')),
        'markets': [summary(v) for v in children] if detailed else ids,
    }


async def page(req: Page) -> Row:
    events = isinstance(req, GetEvents)
    name = 'events' if events else 'markets'
    query: Row = {'limit': req.limit, 'order': 'id', 'ascending': 'false'}
    if req.cursor:
        query['after_cursor'] = req.cursor
    if req.state != 'all':
        query['closed'] = 'true' if req.state == 'closed' else 'false'
    data = await get(GAMMA, '/' + name + '/keyset', **query)
    items = rows(data.get(name))
    ids = {gamma_id(v.get('id')) for v in items}
    if len(items) > req.limit or len(ids) != len(items):
        raise ValueError('Invalid market page')
    if req.state != 'all' and any(v.get('closed') is not (req.state == 'closed') for v in items):
        raise ValueError('Wrong market state')
    cursor = data.get('next_cursor')
    if cursor is not None and (not isinstance(cursor, str) or cursor == req.cursor):
        raise ValueError('Invalid continuation')
    return {
        'data': [event(v, detailed=False) if events else summary(v) for v in items],
        'nextCursor': cursor or None,
    }


def side(raw: object, limit: int | None, *, bid: bool) -> list[list[str]]:
    pairs = [[text(r.get('price')), text(r.get('size'))] for r in reversed(rows(raw))]
    if any(number(pair[0]) >= 1 for pair in pairs):
        raise ValueError('Out-of-range outcome price')
    levels(pairs, len(pairs), bid=bid)
    return pairs[:limit]


async def book(req: GetOrderBook | GetTicker, *, trading: bool = False) -> Row:
    asset_id(req.outcome)
    return await scoped_book(req, await resolve(req.symbol), trading=trading)


async def scoped_book(req: GetOrderBook | GetTicker, market: Instrument, *, trading: bool) -> Row:
    if market.symbol != req.symbol:
        raise ValueError('Mismatched order market')
    key = asset_id(req.outcome)
    selected = market.select(key)
    result = await get(CLOB, '/book', token_id=key)
    if condition(result.get('market')) != market.condition_id or result.get('asset_id') != key:
        raise ValueError('Book belongs to a different market or outcome')
    if result.get('version', 'v1') != market.version:
        raise ValueError('Book protocol differs from Gamma')
    if trading and (
        market.closed
        or not market.active
        or market.accepting_orders is not True
        or market.enable_order_book is not True
        or market.resolution == 'resolved'
        or type(result.get('neg_risk')) is not bool
        or (market.version == 'v1' and market.neg_risk is not result.get('neg_risk'))
    ):
        raise ValueError('Inactive or inconsistent market')
    depth = m.GetOrderBook(
        symbol=req.symbol, limit=req.limit if isinstance(req, GetOrderBook) else 1
    )
    bids = side(result.get('bids'), depth.limit, bid=True)
    asks = side(result.get('asks'), depth.limit, bid=False)
    data = snapshot(depth, bids, asks, text(result.get('timestamp')))
    data.update(
        {
            'outcome': key,
            'label': selected.label,
            'conditionId': market.condition_id,
            'version': market.version,
            'negativeRisk': result.get('neg_risk') is True,
            'tick': decimal_text(result.get('tick_size')),
            'minimum': decimal_text(result.get('min_order_size')),
            'quantityUnit': 'share',
        }
    )
    if isinstance(req, GetTicker):
        data.pop('bids')
        data.pop('asks')
        last = result.get('last_trade_price') or None
        if last is not None and number(last) > 1:
            raise ValueError('Invalid last trade price')
        data.update(
            {'bid': bids[0][0] if bids else None, 'ask': asks[0][0] if asks else None, 'last': last}
        )
    return data


async def read(req: m.Request) -> Row:
    if isinstance(req, Page):
        return await page(req)
    if isinstance(req, prediction.GetEvent):
        data = await get(GAMMA, '/events/' + gamma_id(req.event_id))
        if data.get('id') != req.event_id:
            raise ValueError('Mismatched event')
        return event(data, detailed=True)
    if isinstance(req, (GetOrderBook, GetTicker)):
        return await book(req)
    if isinstance(req, (m.GetInstrument, prediction.GetResolution)):
        market = await resolve(req.symbol)
        data = market.model_dump(mode='json')
        if isinstance(req, prediction.GetResolution):
            data['resolved'] = market.resolution == 'resolved' if market.resolution else None
            data['source'] = 'resolutionStatus' if market.version == 'v2' else 'umaResolutionStatus'
        return data
    raise ValueError('Unknown Polymarket request')
