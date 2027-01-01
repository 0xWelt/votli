"""Discover exact Limitless market instances. Stable series links never authorize rollover."""

import time
from typing import TYPE_CHECKING, Literal

from pydantic import Field

from votli.core import models as m
from votli.core.errors import UnsupportedError
from votli.core.rest import decimal_string, fields, row, rows, text
from votli.core.values import number
from votli.prediction.limitless.client import address, get, milliseconds, slug, uint
from votli.products import prediction
from votli.products.market.book import levels, snapshot


if TYPE_CHECKING:
    from votli.core.values import Row


class Page(m.Request):
    page: int = Field(default=1, ge=1)
    limit: int = Field(default=20, ge=1, le=25)


class GetEvents(Page):
    """List active multi-outcome groups and their individual market slugs."""


class GetInstruments(Page):
    """List active markets for one trading model."""

    model: Literal['clob', 'amm'] = 'clob'


class ResolveSeries(m.Request):
    """Resolve a recurring series to a specific market or group. Never rolls orders forward."""

    series: str


class GetTimeline(m.Symbol):
    """Inspect recurring market slots, times and native trading flags."""

    before: int = Field(default=1, ge=0, le=500)
    after: int = Field(default=4, ge=0, le=500)


class Instrument(prediction.Instrument):
    venue: str = 'limitless'
    market_id: int = Field(gt=0)
    condition_id: str = Field(pattern=r'^0x[0-9a-fA-F]{64}$')
    model: Literal['clob', 'amm']
    price_unit: Literal['probability', 'percent']
    event_id: str | None
    series: str | None
    start_at: str | None
    expires_at: int = Field(gt=0)
    state: str
    expired: bool
    rules: str | None
    exchange: str | None
    adapter: str | None
    fee_module: str | None
    fee_module_type: str | None
    fee_enabled: bool | None
    collateral: str
    currency: str
    decimals: int = Field(ge=0, le=36)


def prices(data: Row, *, clob: bool) -> tuple[str | None, str | None]:
    pair = data.get('prices')
    if pair is None:
        return None, None
    if not isinstance(pair, list) or len(pair) != 2:
        raise ValueError('Expected a pair of prices')
    values = [decimal_string(v) for v in pair]
    if any(number(v) > (1 if clob else 100) for v in values):
        raise ValueError('Invalid market price scale')
    return values[0], values[1]


def instrument(data: Row) -> Instrument:
    if data.get('marketType') != 'single':
        raise ValueError('Select one market within the group')
    clob = data.get('tradeType') == 'clob'
    tokens = row(data.get('tokens')) if clob else {}
    ids = [uint(text(tokens.get(k))) for k in ('yes', 'no')] if clob else ['yes', 'no']
    if ids[0] == ids[1] or '0' in ids:
        raise ValueError('Ambiguous outcome tokens')
    quotes = prices(data, clob=clob)
    venue = row(data.get('venue') or {})
    currency = row(data.get('collateralToken'))
    if data.get('startAt') and milliseconds(data['startAt']) >= int(
        uint(data.get('expirationTimestamp'))
    ):
        raise ValueError('Invalid market window')
    return Instrument.model_validate(
        {
            'symbol': slug(data.get('slug')),
            'question': text(data.get('title')),
            'outcomes': tuple(
                prediction.Outcome(id=ids[i], label=name, price=quotes[i])
                for i, name in enumerate(('YES', 'NO'))
            ),
            'market_id': data.get('id'),
            'condition_id': data.get('conditionId'),
            'model': data.get('tradeType'),
            'price_unit': 'probability' if clob else 'percent',
            'event_id': data.get('groupSlug'),
            'series': data.get('stableSlug'),
            'start_at': data.get('startAt'),
            'expires_at': data.get('expirationTimestamp'),
            'state': text(data.get('status')),
            'expired': data.get('expired'),
            'rules': data.get('description'),
            'exchange': address(venue['exchange']) if venue.get('exchange') else None,
            'adapter': address(venue['adapter']) if venue.get('adapter') else None,
            'fee_module': address(venue['feeModule']) if venue.get('feeModule') else None,
            'fee_module_type': venue.get('feeModuleType'),
            'fee_enabled': row(data.get('metadata') or {}).get('fee'),
            'collateral': address(currency.get('address')),
            'decimals': currency.get('decimals'),
            'currency': text(currency.get('symbol')),
        }
    )


async def resolve(symbol: str) -> Row:
    data = await get(slug(symbol))
    if data.get('slug') != symbol:
        raise ValueError('Require the exact market instance slug')
    return data


def event(data: Row) -> Row:
    if data.get('marketType') != 'group':
        raise ValueError('Expected a group')
    markets = rows(data.get('markets'))
    if len({slug(v.get('slug')) for v in markets}) != len(markets):
        raise ValueError('Duplicate child slug')
    return fields(data, 'title status expired expirationTimestamp') | {
        'eventId': slug(data.get('slug')),
        'markets': [fields(v, 'id slug title status winningOutcomeIndex') for v in markets],
    }


async def page(req: Page) -> Row:
    kind = req.model if isinstance(req, GetInstruments) else 'group'
    data = await get('active', page=req.page, limit=req.limit, tradeType=kind)
    items = rows(data.get('data'))
    total = int(uint(data.get('totalMarketsCount')))
    if len(items) > req.limit or len(items) != len({slug(v.get('slug')) for v in items}):
        raise ValueError('Invalid active page')
    if kind == 'group':
        records = [event(item) for item in items]
    else:
        if any(v.get('tradeType') != kind for v in items):
            raise ValueError('Wrong trading model')
        records = [instrument(v).model_dump(mode='json', exclude={'rules'}) for v in items]
    return {
        'data': records,
        'total': total,
        'page': req.page,
        'nextPage': req.page + 1 if req.page * req.limit < total else None,
    }


def slot(raw: object) -> Row:
    data = row(raw)
    if type(data.get('tradable')) is not bool or milliseconds(data.get('startAt')) >= milliseconds(
        data.get('endAt')
    ):
        raise ValueError('Invalid slot')
    return fields(data, 'slotId state tradable startAt endAt countdownSec index') | {
        'slug': slug(data.get('slug'))
    }


async def timeline(req: GetTimeline) -> Row:
    data = await get(slug(req.symbol) + '/timeline', before=req.before, after=req.after)
    if row(data.get('anchor')).get('slug') != req.symbol:
        raise ValueError('Timeline anchor changed')
    batch = [slot(v) for v in rows(data.get('batch'))]
    if len({v['slug'] for v in batch}) != len(batch):
        raise ValueError('Duplicate slot')
    return {
        'instId': req.symbol,
        'data': batch,
        **{k: slot(data[k]) if data.get(k) else None for k in ('current', 'next')},
    }


def resolution(data: Row, spec: Instrument) -> Row:
    winner = data.get('winningOutcomeIndex')
    payouts = data.get('payoutNumerators')
    result: Row = {
        'instId': spec.symbol,
        'state': spec.state,
        'resolved': spec.state == 'RESOLVED',
        'expiresAt': spec.expires_at,
    }
    if spec.state != 'RESOLVED':
        return result
    if winner is not None and (type(winner) is not int or winner not in (0, 1)):
        raise ValueError('Invalid winning outcome')
    if payouts is not None:
        if not isinstance(payouts, list) or len(payouts) != 2:
            raise ValueError('Invalid payouts')
        positive = [i for i, n in enumerate(payouts) if int(uint(n))]
        if positive != ([winner] if winner is not None else [0, 1]):
            raise ValueError('Inconsistent payouts')
        result['payoutNumerators'] = [uint(n) for n in payouts]
    elif winner is None:
        raise ValueError('Missing split evidence')
    return result | {
        'winner': spec.outcomes[winner].id if winner is not None else None,
        'split': winner is None,
    }


def ladder(raw: object, limit: int, *, bid: bool) -> list[list[str]]:
    pairs = []
    for item in rows(raw):
        price = decimal_string(item.get('price'))
        if number(price) >= 1 or item.get('side') != ('BUY' if bid else 'SELL'):
            raise ValueError('Invalid YES side or price')
        pairs.append([price, uint(item.get('size'))])
    levels(pairs, len(pairs), bid=bid)
    return pairs[:limit]


async def book(req: m.GetOrderBook) -> Row:
    spec = instrument(await resolve(req.symbol))
    if spec.model != 'clob':
        raise UnsupportedError('No order book for AMM', capability='order_book')
    data = await get(spec.symbol + '/orderbook')
    if data.get('tokenId') != spec.outcomes[0].id:
        raise ValueError('Mismatched YES token')
    bids = ladder(data.get('bids'), req.limit, bid=True)
    asks = ladder(data.get('asks'), req.limit, bid=False)
    return (
        snapshot(req, bids, asks, None)
        | {
            'outcome': spec.outcomes[0].id,
            'priceBasis': 'YES',
            'quantityUnit': 'raw',
            'quantityDecimals': 6,
        }
        | fields(data, 'lastTradePrice midpoint adjustedMidpoint minSize')
    )


async def read(req: m.Request) -> Row:
    if isinstance(req, Page):
        return await page(req)
    if isinstance(req, ResolveSeries):
        data = await get('stable/' + slug(req.series))
        if data.get('stableSlug') != req.series:
            raise ValueError('Mismatched series')
        return fields(data, 'slug startAt expirationTimestamp marketType status expired') | {
            'series': req.series,
            'instance': slug(data.get('slug')),
        }
    if isinstance(req, GetTimeline):
        return await timeline(req)
    if isinstance(req, prediction.GetEvent):
        return event(await resolve(req.event_id))
    if isinstance(req, m.GetOrderBook):
        return await book(req)
    return await details(req)


async def details(req: m.Request) -> Row:
    if isinstance(req, (prediction.GetResolution, m.GetInstrument, m.GetTicker)):
        raw = await resolve(req.symbol)
        info = instrument(raw)
        if isinstance(req, prediction.GetResolution):
            return resolution(raw, info)
        if isinstance(req, m.GetTicker):
            return {
                'instId': info.symbol,
                'state': info.state,
                'priceUnit': info.price_unit,
                'outcomes': [v.model_dump(mode='json') for v in info.outcomes],
                'expiresAt': info.expires_at,
                'pastDeadline': time.time_ns() // 1000000 >= info.expires_at,
            }
        return info.model_dump(mode='json')
    raise ValueError('Unknown Limitless query')
