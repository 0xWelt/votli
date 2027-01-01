"""Kalshi counts contracts ahead at the same price on the same side."""

from typing import Self

from pydantic import Field, model_validator

from votli.core.rest import identifier, row, rows, text
from votli.core.values import Row, number
from votli.exchanges.kalshi import market, read
from votli.exchanges.kalshi.auth import Session
from votli.exchanges.kalshi.client import ticker
from votli.products.prediction import GetEvent


class GetOrderQueuePosition(read.GetOrder):
    """Inspect the queue only if the same order remains resting during the read."""


class GetOrderQueuePositions(read.Account):
    """Contracts ahead for resting orders on selected markets of one subaccount."""

    market_tickers: str | None = Field(default=None, description='Comma-separated market tickers')
    event_ticker: str | None = Field(
        default=None, description='One event under the native open filter'
    )

    @model_validator(mode='after')
    def selector(self) -> Self:
        if (self.market_tickers is None) == (self.event_ticker is None):
            raise ValueError('Choose exactly one market list or event')
        if self.event_ticker is not None:
            ticker(self.event_ticker)
        else:
            names = [ticker(v) for v in text(self.market_tickers).split(',')]
            if len(set(names)) != len(names):
                raise ValueError('Duplicate market ticker')
        return self


def ahead(item: Row, subaccount: int) -> str:
    owner = item.get('subaccount_number', subaccount)
    value = text(item.get('queue_position_fp'))
    number(value)
    if type(owner) is not int or owner != subaccount or len(value.partition('.')[2]) > 2:
        raise ValueError('Unexpected subaccount or fixed-point quantity')
    return value


async def single(req: GetOrderQueuePosition) -> Row:
    session = Session()
    before = await read.lookup(session, req)
    result: Row = {
        'instId': req.symbol,
        'subaccount': req.subaccount,
        'orderId': req.order_id,
        'quantityUnit': 'contract',
        'contractsAhead': None,
    }
    if before.get('state') != 'resting':
        return result | before
    code, body = await session.fetch('/portfolio/orders/' + req.order_id + '/queue_position')
    if code == 404:
        return result | {'status': 'unknown'}
    if code != 200 or row(body).get('error'):
        raise ValueError('Kalshi queue lookup failed')
    data = row(body)
    if (
        data.get('order_id', req.order_id) != req.order_id
        or data.get('market_ticker', req.symbol) != req.symbol
    ):
        raise ValueError('Mismatched queue entry')
    count = ahead(data, req.subaccount)
    after = await read.lookup(session, req)
    if before != after:
        return result | after | {'changedDuringLookup': True}
    return result | after | {'changedDuringLookup': False, 'contractsAhead': count}


async def listing(req: GetOrderQueuePositions) -> Row:
    session = Session()
    if req.event_ticker is not None:
        event = await market.read(GetEvent(event_id=req.event_ticker))
        allowed = {ticker(i.get('symbol')) for i in rows(event.get('markets'))}
    else:
        allowed = set(text(req.market_tickers).split(','))
    selectors = req.model_dump(exclude_none=True)
    body = await session.get('/portfolio/orders/queue_positions', **selectors)
    data = []
    seen = set()
    for entry in rows(body.get('queue_positions')):
        oid = identifier(text(entry.get('order_id')))
        symbol = ticker(entry.get('market_ticker'))
        if oid in seen or symbol not in allowed or entry.get('status', 'resting') != 'resting':
            raise ValueError('Unexpected queue position')
        seen.add(oid)
        data.append(
            {'instId': symbol, 'orderId': oid, 'contractsAhead': ahead(entry, req.subaccount)}
        )
    return selectors | {
        'scope': 'resting_orders',
        'quantityUnit': 'contract',
        'data': data,
        'count': len(data),
    }
