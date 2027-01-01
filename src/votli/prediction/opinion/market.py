"""Bind Opinion books to the binary market question and the selected token."""

from typing import TYPE_CHECKING, Literal

from pydantic import Field

from votli.core import models as m
from votli.core.rest import fields, row, rows, text
from votli.core.values import epoch_ms, number, positive
from votli.prediction.opinion.client import address, digest, get, identifier, page_info, token
from votli.products import prediction
from votli.products.market.book import levels, snapshot


if TYPE_CHECKING:
    from votli.core.values import Row


class Page(m.Request):
    page: int = Field(default=1, ge=1)
    limit: int = Field(default=10, ge=1, le=20)
    state: Literal['activated', 'resolved', 'all'] = 'activated'
    sort_by: int = Field(
        default=1, ge=1, le=8, description='Native order, 1 newest, 2 ending, 3-8 volume.'
    )
    label_id: int | None = Field(default=None, ge=1)


class GetEvents(Page):
    """Find categorical parents and their individual binary market IDs."""


class GetInstruments(Page):
    """List binary Opinion markets. Check details before trading."""


class GetOrderBook(m.GetOrderBook):
    """Read one binary token book and retain the venue timestamp."""

    outcome: str


class GetTicker(m.GetTicker):
    """Read the last reported trade for one token."""

    outcome: str


class GetPriceHistory(m.Symbol):
    """Read native price points. Timestamps and optional bounds are Unix seconds."""

    outcome: str
    interval: Literal['1m', '1h', '1d', '1w', 'max'] = '1d'
    start_at: int | None = Field(default=None, ge=0)
    end_at: int | None = Field(default=None, ge=0)


class Resolution(m.Model):
    phase: Literal['proposed', 'disputed', 'finalized']
    proposed_token_id: str | None
    dispute_deadline: int | None


class Instrument(prediction.Instrument):
    venue: str = 'opinion'
    state: str
    condition_id: str
    question_id: str
    chain_id: str
    quote_token: str
    rules: str | None
    cutoff_at: int = Field(ge=0)
    resolved_at: int = Field(ge=0)
    result_token_id: str | None
    resolution: Resolution | None


STATES = {1: 'Created', 2: 'Activated', 3: 'Resolving', 4: 'Resolved', 5: 'Failed', 6: 'Deleted'}


def identity(data: Row, *, categorical: bool = False) -> tuple[str, str]:
    kind = data.get('marketType')
    status = data.get('status')
    if type(kind) is not int or kind != int(categorical):
        raise ValueError('Unexpected market type')
    if type(status) is not int or status not in STATES or STATES[status] != data.get('statusEnum'):
        raise ValueError('Unknown or inconsistent Opinion status')
    return identifier(data.get('marketId')), STATES[status]


def outcomes(data: Row) -> tuple[prediction.Outcome, ...]:
    choices = tuple(
        prediction.Outcome(id=token(data.get(k + 'TokenId')), label=text(data.get(k + 'Label')))
        for k in ('yes', 'no')
    )
    if choices[0].id == choices[1].id or choices[0].label == choices[1].label:
        raise ValueError('Ambiguous outcome mapping')
    return choices


def instrument(data: Row) -> Instrument:
    market_id, state = identity(data)
    native = data.get('resolution')
    resolution = None
    if native is not None:
        proposal = row(native)
        resolution = Resolution.model_validate(
            {
                'phase': proposal.get('phase'),
                'proposed_token_id': proposal.get('proposedTokenId') or None,
                'dispute_deadline': proposal.get('disputeDeadline'),
            }
        )
    info = Instrument.model_validate(
        {
            'symbol': market_id,
            'question': data.get('marketTitle'),
            'outcomes': outcomes(data),
            'state': state,
            'condition_id': digest(data.get('conditionId')),
            'question_id': digest(data.get('questionId')),
            'chain_id': identifier(data.get('chainId')),
            'quote_token': address(data.get('quoteToken')),
            'rules': data.get('rules'),
            'cutoff_at': data.get('cutoffAt'),
            'resolved_at': data.get('resolvedAt', 0),
            'result_token_id': data.get('resultTokenId') or None,
            'resolution': resolution,
        }
    )
    if info.result_token_id:
        info.select(info.result_token_id)
    if resolution and resolution.proposed_token_id:
        info.select(resolution.proposed_token_id)
    return info


async def resolve(symbol: str) -> Instrument:
    raw = await get('/market/' + identifier(symbol))
    info = instrument(row(raw.get('data')))
    if info.symbol != symbol:
        raise ValueError('Wrong Opinion market')
    return info


def summary(data: Row) -> Row:
    result = fields(data, 'marketTitle statusEnum cutoffAt volume volume24h quoteToken chainId') | {
        'symbol': identifier(data.get('marketId'))
    }
    try:
        result['outcomes'] = [choice.model_dump() for choice in outcomes(data)]
    except ValueError:
        result['warning'] = 'Incomplete or ambiguous outcome mapping.'
    return result


def event(data: Row, *, detailed: bool) -> Row:
    parent, state = identity(data, categorical=True)
    children = rows(data.get('childMarkets'))
    keys = [identifier(r.get('marketId')) for r in children]
    if len(set(keys)) != len(keys):
        raise ValueError('Duplicate child market ID')
    return {
        'eventId': parent,
        'title': text(data.get('marketTitle')),
        'state': state,
        'markets': [summary(r) for r in children] if detailed else keys,
    }


async def page(req: Page) -> Row:
    categorical = isinstance(req, GetEvents)
    query: Row = {
        'marketType': int(categorical),
        'page': req.page,
        'limit': req.limit,
        'sortBy': req.sort_by,
    }
    if req.state != 'all':
        query['status'] = req.state
    if req.label_id:
        query['labelId'] = req.label_id
    data = await get('/market', **query)
    items = rows(data.get('list'))
    identities = [identity(r, categorical=categorical) for r in items]
    if len({key for key, _ in identities}) != len(items):
        raise ValueError('Duplicate Opinion market')
    if req.state != 'all' and any(state.lower() != req.state for _, state in identities):
        raise ValueError('Unexpected Opinion market state')
    return page_info(data, items, req.page, req.limit) | {
        'data': [event(r, detailed=False) if categorical else summary(r) for r in items]
    }


def price(raw: object) -> str:
    value = text(raw)
    if number(value) > 1:
        raise ValueError('Out-of-range outcome price')
    return value


def side(raw: object, limit: int, *, bid: bool) -> list[list[str]]:
    pairs = [[price(r.get('price')), text(r.get('size'))] for r in rows(raw)]
    levels(pairs, len(pairs), bid=bid)
    return pairs[:limit]


async def history(req: GetPriceHistory) -> Row:
    query: Row = {'token_id': req.outcome, 'interval': req.interval}
    if req.start_at is not None:
        query['start_at'] = req.start_at
    if req.end_at is not None:
        query['end_at'] = req.end_at
    result = await get('/token/price-history', **query)
    if result.get('tokenId', req.outcome) != req.outcome:
        raise ValueError('Unexpected history token')
    outside = False
    values = []
    previous = None
    for sample in rows(result.get('history')):
        stamp = sample.get('t')
        if type(stamp) is not int or stamp < 0 or (previous is not None and stamp >= previous):
            raise ValueError('Inconsistent price series')
        if (req.start_at is not None and stamp < req.start_at) or (
            req.end_at is not None and stamp > req.end_at
        ):
            outside = True
        previous = stamp
        values.append({'t': stamp, 'p': price(sample.get('p'))})
    data: Row = {'interval': req.interval, 'timestampUnit': 's', 'history': values}
    if outside:
        data['warning'] = 'Native sample times extend beyond the requested bounds.'
    return data


async def quote(req: GetOrderBook | GetTicker | GetPriceHistory) -> Row:
    key = token(req.outcome)
    if (
        isinstance(req, GetPriceHistory)
        and req.start_at is not None
        and req.end_at is not None
        and req.start_at >= req.end_at
    ):
        raise ValueError('Expected an increasing time window')
    info = await resolve(req.symbol)
    choice = info.select(key)
    common: Row = {
        'instId': info.symbol,
        'outcome': key,
        'label': choice.label,
        'conditionId': info.condition_id,
        'questionId': info.question_id,
        'quantityUnit': 'share',
    }
    if isinstance(req, GetPriceHistory):
        return common | await history(req)
    data = await get(
        '/token/orderbook' if isinstance(req, GetOrderBook) else '/token/latest-price', token_id=key
    )
    if data.get('tokenId') != key:
        raise ValueError('Unexpected token ID')
    stamp = epoch_ms(data.get('timestamp'))
    if isinstance(req, GetTicker):
        positive(data.get('size'))
        return (
            common
            | fields(data, 'side size')
            | {'last': price(data.get('price')), 'timestamp': stamp}
        )
    if digest(data.get('market')) != info.question_id:
        raise ValueError('Mismatched book question')
    return common | snapshot(
        req,
        side(data.get('bids'), req.limit, bid=True),
        side(data.get('asks'), req.limit, bid=False),
        stamp,
    )


async def read(req: m.Request) -> Row:
    if isinstance(req, Page):
        return await page(req)
    if isinstance(req, prediction.GetEvent):
        raw = await get('/market/categorical/' + identifier(req.event_id))
        detail = event(row(raw.get('data')), detailed=True)
        if detail['eventId'] != req.event_id:
            raise ValueError('Wrong Opinion event')
        return detail
    if isinstance(req, (GetOrderBook, GetTicker, GetPriceHistory)):
        return await quote(req)
    if isinstance(req, (m.GetInstrument, prediction.GetResolution)):
        info = await resolve(req.symbol)
        result = info.model_dump(mode='json')
        if isinstance(req, prediction.GetResolution):
            result['resolved'] = (
                info.state == 'Resolved'
                and info.result_token_id is not None
                and (not info.resolution or info.resolution.phase == 'finalized')
            )
            if info.state == 'Resolved' and not result['resolved']:
                result['warning'] = 'Final outcome unconfirmed.'
            result['source'] = 'market.resultTokenId'
        return result
    raise ValueError('Unknown Opinion request')
