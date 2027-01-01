"""Subscription snapshot for one outcome only. Never synthesize a complementary bid."""

from typing import TYPE_CHECKING

from votli.core.rest import one, rows, text
from votli.core.values import epoch_ms
from votli.prediction.forecastex.client import Session, identifier
from votli.prediction.forecastex.market import resolve


if TYPE_CHECKING:
    from votli.core import models as m
    from votli.core.values import Row


AVAILABILITY = {
    'R': 'realtime',
    'D': 'delayed',
    'Z': 'frozen',
    'Y': 'frozen_delayed',
    'N': 'not_subscribed',
    'O': 'acknowledgement_required',
}


async def snapshot(session: Session, symbol: str) -> Row:
    data = await session.get(
        '/iserver/marketdata/snapshot', conids=symbol, fields='31,84,85,86,88,7059,6509'
    )
    if data == []:
        return {}
    item = one(rows(data))
    if identifier(item.get('conid')) != symbol:
        raise ValueError('Unrelated IBKR quote')
    return item


async def ticker(req: m.GetTicker) -> Row:
    symbol = identifier(req.symbol)
    session = Session.load()
    await session.brokerage()
    info = await resolve(session, symbol)
    candidates = rows(await session.get('/iserver/secdef/search', symbol=info.product_code))
    if not any(
        identifier(r.get('conid')) == info.event_id and r.get('symbol') == info.product_code
        for r in candidates
    ):
        raise ValueError('No matching forecast underlier in security definitions')
    # The initial snapshot registers the requested fields with IBKR.
    data = await snapshot(session, symbol)
    if not any(key in data for key in ('31', '84', '86')) and str(data.get('6509', ''))[:1] not in (
        'N',
        'O',
    ):
        data = await snapshot(session, symbol)
    availability = text(data['6509']) if '6509' in data else ''
    access = AVAILABILITY.get(availability[:1], 'unverified')
    output: Row = {
        'instId': symbol,
        'side': info.side,
        'availability': availability,
        'timeline': access,
        'quantityUnit': 'contract',
    }
    if '_updated' in data:
        output['timestamp'] = epoch_ms(data['_updated'])
    for key, name in (
        ('31', 'last'),
        ('7059', 'lastSize'),
        ('84', 'bid'),
        ('85', 'askSize'),
        ('86', 'ask'),
        ('88', 'bidSize'),
    ):
        if key in data:
            output[name] = text(data[key])
    if not any(name in output for name in ('bid', 'ask', 'last')):
        output.update(
            status='unknown', warning='Quote not ready or unavailable. Check data permissions.'
        )
    elif (
        access != 'realtime'
        or 'timestamp' not in output
        or 'bid' not in output
        or 'ask' not in output
    ):
        output['warning'] = (
            'Incomplete or unverified real-time quote. Preserve native field prefixes.'
        )
    elif str(output.get('last', '')).startswith(('C', 'H')):
        output['warning'] = 'Last price is flagged as a previous close or trading halt.'
    return output
