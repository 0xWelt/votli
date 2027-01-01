"""Resolve the tradable conid separately from the IBKR event underlier."""

import re
from datetime import date
from typing import TYPE_CHECKING, Literal

from votli.core import models as m
from votli.core.rest import decimal_string, fields, row, rows, text
from votli.exchanges.forecastex.client import VENUE, Session, identifier
from votli.products import prediction
from votli.products.market.catalog import catalog_snapshot


if TYPE_CHECKING:
    from votli.core.values import Row


class GetEvents(m.Request):
    """Find ForecastEx underliers in the IBKR category tree."""


class GetInstruments(m.Request):
    """List individual contract IDs under one underlying conid."""

    event_id: str
    side: Literal['Y', 'N'] | None = None
    expiration: str | None = None


class GetContractRules(m.Symbol):
    """Inspect the named source and expected times. These do not establish a payout."""


class GetTradingSchedule(m.Symbol):
    """Read recurring exchange hours in the supplied timezone."""


class Instrument(prediction.Instrument):
    venue: str = 'forecastex'
    event_id: str
    product_code: str
    market_name: str
    side: Literal['Y', 'N']
    expiration: str
    strike: str
    strike_label: str | None
    measured_period: str | None


def expiry(raw: object) -> str:
    value = text(raw)
    if not re.fullmatch('[0-9]{8}', value):
        raise ValueError('Expected YYYYMMDD expiration')
    date.fromisoformat(value)
    return value


def listed(data: Row) -> None:
    if data.get('exchange') != VENUE:
        raise ValueError('Not a ForecastEx contract')


def underliers(tree: Row) -> Row:
    groups = tree.get('categories')
    if isinstance(groups, list):
        entries = [(text(g.get('id')), g) for g in rows(groups)]
    else:
        entries = [(text(k), row(v)) for k, v in row(groups).items()]
    data = []
    for key, category in entries:
        group = category.get('markets')
        if group is None:
            continue
        for item in rows(group):
            if item.get('exchange') != VENUE:
                continue
            data.append(
                {
                    'categoryId': key,
                    'categoryName': text(category.get('name')),
                    'eventId': identifier(item.get('conid')),
                    'name': text(item.get('name')),
                    'productCode': text(item.get('symbol')),
                }
            )
    return fields(tree, 'as_of') | {'data': data}


def side(data: Row) -> Literal['Y', 'N']:
    value = data.get('side')
    if value not in ('Y', 'N'):
        raise ValueError('Invalid ForecastEx side')
    return 'Y' if value == 'Y' else 'N'


async def contracts(session: Session, req: prediction.GetEvent | GetInstruments) -> Row:
    key = identifier(req.event_id)
    if isinstance(req, GetInstruments) and req.expiration is not None:
        expiry(req.expiration)
    data = await session.forecast('contract/market', underlyingConid=key, exchange=VENUE)
    listed(data)
    product = text(data.get('symbol'))
    output = []
    seen = set()
    for entry in rows(data.get('contracts')):
        symbol = identifier(entry.get('conid'))
        if (
            symbol in seen
            or key == symbol
            or identifier(entry.get('underlying_conid')) != key
            or entry.get('exchange', VENUE) != VENUE
        ):
            raise ValueError('Ambiguous or unrelated contract')
        seen.add(symbol)
        name = side(entry)
        expiration = expiry(entry.get('expiration'))
        if isinstance(req, GetInstruments) and (
            (req.side and req.side != name) or (req.expiration and req.expiration != expiration)
        ):
            continue
        output.append(
            fields(entry, 'strike_label expiry_label time_specifier')
            | {
                'symbol': symbol,
                'side': name,
                'expiration': expiration,
                'strike': decimal_string(entry.get('strike')),
            }
        )
    return {
        'eventId': key,
        'marketName': text(data.get('market_name')),
        'productCode': product,
        **(
            catalog_snapshot(output, len(seen))
            if isinstance(req, GetInstruments)
            else {'data': output}
        ),
    }


async def resolve(session: Session, symbol: str) -> Instrument:
    data = await session.forecast('contract/details', conid=identifier(symbol))
    listed(data)
    yes = identifier(data.get('conid_yes'))
    no = identifier(data.get('conid_no'))
    key = identifier(data.get('underlying_conid'))
    name = side(data)
    if len({yes, no, key}) != 3 or symbol != (yes if name == 'Y' else no):
        raise ValueError('Inconsistent outcome conids')
    return Instrument.model_validate(
        {
            'symbol': symbol,
            'event_id': key,
            'question': data.get('question'),
            'outcomes': (
                prediction.Outcome(id=yes, label='YES'),
                prediction.Outcome(id=no, label='NO'),
            ),
            'side': name,
            'market_name': data.get('market_name'),
            'product_code': text(data.get('symbol')),
            'strike': decimal_string(data.get('strike')),
            'strike_label': data.get('strike_label'),
            'measured_period': data.get('measured_period'),
            'expiration': expiry(data.get('expiration')),
        }
    )


async def rules(session: Session, spec: Instrument) -> Row:
    data = await session.forecast('contract/rules', conid=spec.symbol)
    if (
        data.get('product_code') != spec.product_code
        or data.get('market_name') != spec.market_name
        or data.get('exchange', VENUE) != VENUE
        or identifier(data.get('conid', spec.symbol)) != spec.symbol
        or (spec.measured_period and spec.measured_period != data.get('measured_period'))
    ):
        raise ValueError('Mismatched ForecastEx rules')
    for field in ('last_trade_time', 'release_time', 'payout_time'):
        value = data.get(field)
        if value is not None and (type(value) is not int or not 10**9 <= value < 10**10):
            raise ValueError('Expected Unix seconds')
    return fields(
        data,
        'asset_class description market_name measured_period threshold source_agency data_and_resolution_link last_trade_time product_code market_rules_link release_time payout_time payout price_increment exchange_timezone',
    ) | {'instId': spec.symbol, 'timestampUnit': 's'}


async def schedule(session: Session, spec: Instrument) -> Row:
    data = await session.forecast('contract/schedules', conid=spec.symbol)
    if identifier(data.get('conid', spec.symbol)) != spec.symbol:
        raise ValueError('Unrelated schedule')
    days = []
    for entry in rows(data.get('trading_schedules')):
        hours = [
            {'open': text(r.get('open')), 'close': text(r.get('close'))}
            for r in rows(entry.get('trading_times'))
        ]
        days.append({'day': text(entry.get('day_of_week')), 'hours': hours})
    return {'instId': spec.symbol, 'timezone': text(data.get('timezone')), 'days': days}


async def read(req: m.Request) -> Row:
    session = Session.load()
    if isinstance(req, GetEvents):
        return underliers(await session.forecast('category/tree'))
    if isinstance(req, (prediction.GetEvent, GetInstruments)):
        return await contracts(session, req)
    if isinstance(req, m.GetInstrument):
        return (await resolve(session, req.symbol)).model_dump(mode='json')
    if isinstance(req, GetContractRules):
        return await rules(session, await resolve(session, req.symbol))
    if isinstance(req, GetTradingSchedule):
        return await schedule(session, await resolve(session, req.symbol))
    raise ValueError('Unknown ForecastEx request')
