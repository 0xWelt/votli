"""HyperCore HIP-4 questions, outcome markets and two native side tokens."""

import re
from dataclasses import dataclass
from typing import TYPE_CHECKING

from pydantic import Field

from votli.core import models as m
from votli.core.rest import fields, row, rows, text
from votli.core.values import number, positive
from votli.exchanges.hyperliquid import market
from votli.exchanges.hyperliquid.client import info
from votli.products import prediction
from votli.products.market.catalog import catalog_snapshot


if TYPE_CHECKING:
    from votli.core.values import Row


OFFSET = 100_000_000


class GetEvents(m.Request):
    """List the native questions and their named and fallback outcome IDs."""


class GetInstruments(m.Request):
    """List active native outcomes. Use an outcome number as --symbol."""

    event_id: str | None = None
    search: str | None = Field(default=None, min_length=1, max_length=90)


class Side(m.Symbol):
    outcome: str = Field(
        pattern='^[01]$', description='Native binary side index 0 or 1 from sideSpecs'
    )


class GetTicker(Side):
    """Read the native allMids entry for one exact outcome and side."""


class GetOrderBook(Side, m.GetOrderBook):
    """Top levels of a single side token on the native merged book."""


class Token(prediction.Outcome):
    coin: str
    token: str
    asset_id: int


class Instrument(prediction.Instrument):
    venue: str = 'hyperliquid'
    event_id: str | None
    outcomes: tuple[Token, Token]
    rules: str | None
    description: str
    quote: str | None
    deployer: str | None
    fee_scale: str | None
    size_decimals: int = 0
    max_price_decimals: int = 8


def native_id(raw: object) -> int:
    if not re.fullmatch('0|[1-9][0-9]{0,8}', text(raw)):
        raise ValueError('Expected a native outcome or question ID')
    return int(str(raw))


def encoding(symbol: str, index: str) -> int:
    if index not in ('0', '1'):
        raise ValueError('Expected side 0 or 1')
    code = native_id(symbol) * 10 + int(index)
    if OFFSET + code >= 2**32:
        raise ValueError('Outcome exceeds the native order asset range')
    return code


def parameters(description: str) -> dict[str, str]:
    result = {}
    if description:
        for pair in description.split('|'):
            key, sep, value = pair.partition(':')
            if not sep or not key or key in result:
                raise ValueError('Malformed outcome template')
            result[key] = value
    return result


def substitute(raw: str, params: dict[str, str]) -> str:
    def replace(match: re.Match[str]) -> str:
        return text(params.get(match[1]))

    return re.sub(r'\{([a-zA-Z0-9_]+)\}', replace, raw)


def label(data: Row, templates: dict[str, Row]) -> tuple[str, str | None]:
    name = text(data.get('name'))
    if not name.startswith('template:'):
        return name, None
    template = templates.get(name.removeprefix('template:'))
    if not template:
        raise ValueError('Unknown outcome template')
    params = parameters(str(data.get('description', '')))
    return substitute(text(template.get('name')), params), substitute(
        text(template.get('description')), params
    )


def token(data: Row, index: int, side: Row) -> Token:
    symbol = str(market.uint(data.get('outcome')))
    code = encoding(symbol, str(index))
    name = text(side.get('name'))
    if name.startswith('template:'):
        name = substitute(
            name.removeprefix('template:'), parameters(str(data.get('description', '')))
        )
    return Token(
        id=str(index), label=name, coin=f'#{code}', token=f'+{code}', asset_id=OFFSET + code
    )


def instrument(data: Row, templates: dict[str, Row], event_id: str | None = None) -> Instrument:
    side_specs = rows(data.get('sideSpecs'))
    if len(side_specs) != 2:
        raise ValueError('Expected exactly two sides')
    sides = (token(data, 0, side_specs[0]), token(data, 1, side_specs[1]))
    if sides[0].label == sides[1].label:
        raise ValueError('Ambiguous sides')
    title, rules = label(data, templates)
    return Instrument.model_validate(
        {
            'symbol': str(market.uint(data.get('outcome'))),
            'event_id': event_id,
            'question': title,
            'quote': data.get('quoteToken'),
            'deployer': data.get('venue'),
            'rules': rules,
            'description': data.get('description'),
            'fee_scale': data.get('deployerFeeScale'),
            'outcomes': sides,
        }
    )


def members(raw: object) -> list[str]:
    if not isinstance(raw, list) or any(type(v) is not int for v in raw):
        raise ValueError('Malformed outcome group')
    result = [str(market.uint(v)) for v in raw]
    if len(set(result)) != len(result):
        raise ValueError('Duplicate outcome')
    return result


@dataclass
class Catalog:
    events: dict[str, Row]
    contracts: dict[str, Instrument]

    def resolve(self, symbol: str) -> Instrument:
        if symbol not in self.contracts:
            raise ValueError('Unknown outcome')
        return self.contracts[symbol]


async def template_map(records: list[Row]) -> dict[str, Row]:
    if not any(text(v.get('name')).startswith('template:') for v in records):
        return {}
    templates = rows(await info('outcomeTemplates'))
    values = {text(item.get('id')): item for item in templates}
    if len(values) != len(templates):
        raise ValueError('Duplicate outcome template')
    return values


async def catalog() -> Catalog:
    metadata = row(await info('outcomeMeta'))
    active = rows(metadata.get('outcomes'))
    questions = rows(metadata.get('questions', []))
    templates = await template_map(active + questions)
    events = {}
    parents = {}
    for entry in questions:
        name, rules = label(entry, templates)
        key = str(market.uint(entry.get('question')))
        named = members(entry.get('namedOutcomes'))
        settled = members(entry.get('settledNamedOutcomes', []))
        fallback = str(market.uint(entry.get('fallbackOutcome')))
        if key in events or fallback in named:
            raise ValueError('Duplicate question or conflicting fallback')
        for symbol in [*named, fallback]:
            if symbol in parents:
                raise ValueError('Outcome has conflicting parents')
            parents[symbol] = key
        events[key] = {
            'eventId': key,
            'name': name,
            'rules': rules,
            'named': named,
            'fallback': fallback,
            'settled': settled,
            **fields(entry, 'description'),
        }
    contracts = {}
    for entry in active:
        key = str(market.uint(entry.get('outcome')))
        if key in contracts:
            raise ValueError('Duplicate outcome ID')
        contracts[key] = instrument(entry, templates, parents.get(key))
    return Catalog(events, contracts)


async def historical_instrument(symbol: str) -> tuple[Instrument, Row | None]:
    result = await info('settledOutcome', outcome=native_id(symbol))
    if result is None:
        return (await catalog()).resolve(symbol), None
    data = row(result)
    spec = row(data.get('spec'))
    if str(market.uint(spec.get('outcome'))) != symbol or number(data.get('settleFraction')) > 1:
        raise ValueError('Invalid settlement evidence')
    return instrument(spec, await template_map([spec])), data


async def resolution(symbol: str) -> Row:
    contract, data = await historical_instrument(symbol)
    if data is None:
        return {'instId': symbol, 'settled': False}
    return (
        contract.model_dump(mode='json')
        | fields(data, 'settleFraction details')
        | {'settled': True}
    )


async def read(req: m.Request) -> Row:
    if isinstance(req, prediction.GetResolution):
        return await resolution(req.symbol)
    data = await catalog()
    if isinstance(req, GetEvents):
        return {'data': list(data.events.values())}
    if isinstance(req, prediction.GetEvent):
        if req.event_id not in data.events:
            raise ValueError('Unknown question')
        return data.events[req.event_id]
    if isinstance(req, GetInstruments):
        if req.event_id and req.event_id not in data.events:
            raise ValueError('Unknown question')
        return catalog_snapshot(
            [
                v.model_dump(mode='json', exclude={'rules'})
                for v in data.contracts.values()
                if (
                    not req.search
                    or req.search.casefold()
                    in f'{v.symbol} {v.question} {v.description}'.casefold()
                )
                and (req.event_id is None or req.event_id == v.event_id)
            ],
            len(data.contracts),
        )
    if isinstance(req, m.GetInstrument):
        spec = data.resolve(req.symbol)
        return spec.model_dump(mode='json') | {
            'event': data.events.get(spec.event_id) if spec.event_id else None
        }
    if isinstance(req, Side):
        return await quote(data.resolve(req.symbol), req)
    raise ValueError('Unknown outcome query')


async def quote(spec: Instrument, req: Side) -> Row:
    side = spec.outcomes[int(req.outcome)]
    if isinstance(req, GetOrderBook):
        result = await market.depth(
            m.GetOrderBook(symbol=side.coin, limit=req.limit), side.asset_id
        )
    else:
        mid = text(row(await info('allMids')).get(side.coin))
        if positive(mid) >= 1:
            raise ValueError('Invalid outcome midpoint')
        result = {'midPx': mid, 'assetId': side.asset_id}
    return result | {
        'instId': spec.symbol,
        'sideIndex': req.outcome,
        'coin': side.coin,
        'label': side.label,
    }
