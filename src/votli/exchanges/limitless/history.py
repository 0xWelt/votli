"""Public observations for exactly one Limitless market instance."""

import re
from decimal import Decimal
from itertools import pairwise
from typing import Literal

from pydantic import Field

from votli.core import models as m
from votli.core.errors import UnsupportedError
from votli.core.rest import decimal_string, rows, text
from votli.core.values import Row, epoch_ms, number
from votli.exchanges.limitless import market
from votli.exchanges.limitless.client import get, milliseconds, uint
from votli.products.market import prints


LOOKBACK = {
    '5m': 300,
    '1h': 3600,
    '6h': 21600,
    '1d': 86400,
    '1w': 604800,
    '1m': 2592000,
    'all': None,
}


class GetPriceHistory(m.Symbol):
    """Read newest-first native YES prices for a single exact market slug."""

    interval: Literal['5m', '1h', '6h', '1d', '1w', '1m', 'all'] = Field(
        default='1d',
        description='Requested lookback. 1m means 30 days. Sampling varies with market age.',
    )


async def prices(req: GetPriceHistory) -> Row:
    info = market.instrument(await market.resolve(req.symbol))
    response = await get(info.symbol + '/historical-price', interval=req.interval)
    if response.get('title') != info.question or response.get('marketStatus') != info.state:
        raise ValueError('Limitless price history identity or status changed')
    series: list[Row] = []
    previous = None
    for item in rows(response.get('prices')):
        stamp = epoch_ms(text(item.get('timestamp')))
        price = item.get('price')
        if (
            (previous is not None and stamp >= previous)
            or type(price) not in (int, Decimal)
            or number(decimal_string(price)) > 1
        ):
            raise ValueError('Invalid Limitless YES price series')
        series.append({'t': stamp, 'p': decimal_string(price)})
        previous = stamp

    result: Row = {
        'instId': info.symbol,
        'conditionId': info.condition_id,
        'outcome': info.outcomes[0].id,
        'label': 'YES',
        'model': info.model,
        'state': info.state,
        'interval': req.interval,
        'lookbackSeconds': LOOKBACK[req.interval],
        'timestampUnit': 'ms',
        'order': 'newest_first',
        'priceUnit': 'probability',
        'count': len(series),
        'history': series,
    }
    if info.model == 'amm':
        result['warning'] = 'The venue may insert 0.5 in AMM buckets without trades.'
    elif info.state == 'RESOLVED' and series:
        result['warning'] = (
            'The newest observation may be a final payout. Verify resolution separately.'
        )
    return result


TRADE_LIMIT = 100


class GetRecentTrades(m.GetRecentTrades):
    """One newest-first page of finalized trades for the selected CLOB market."""

    page: int = Field(default=1, ge=1)
    limit: int = Field(default=TRADE_LIMIT, ge=1, le=TRADE_LIMIT)


def event(req: GetRecentTrades, info: market.Instrument, item: Row) -> Row:
    outcome = info.select(uint(text(item.get('tokenId'))))
    tx = text(item.get('txHash'))
    side = item.get('side')
    price = item.get('price')
    if (
        item.get('status', 'MINED') != 'MINED'
        or type(side) is not int
        or side not in (0, 1)
        or not re.fullmatch('0x[0-9a-fA-F]{64}', tx)
        or type(price) not in (int, Decimal)
        or number(decimal_string(price)) > 1
    ):
        raise ValueError('Invalid Limitless CLOB trade')
    quantity = uint(text(item.get('matchedSize')))
    cost = uint(text(item.get('takerAmount')))
    if cost != uint(text(item.get('makerAmount'))):
        raise ValueError('Inconsistent collateral cost')
    # Keep the transaction hash separate. The feed has no individual trade ID.
    return prints.trade(
        req,
        info.symbol,
        None,
        price,
        quantity,
        ('buy', 'sell')[side],
        milliseconds(item.get('createdAt')),
        allow_missing_id=True,
    ) | {'outcome': outcome.id, 'label': outcome.label, 'txHash': tx, 'collateralCostRaw': cost}


def pages(req: GetRecentTrades, data: Row, count: int) -> int:
    total = data.get('totalRows')
    last = data.get('totalPages')
    if type(last) is not int:
        raise ValueError('Invalid Limitless trade page count')
    if not count and last == 0 and total is None:
        return 0
    if (
        type(total) is not int
        or total < 0
        or type(data.get('limit')) is not int
        or data['limit'] != req.limit
        or type(data.get('page')) is not int
        or data['page'] != req.page
        or (total + req.limit - 1) // req.limit != last
        or count != max(0, min(req.limit, total - (req.page - 1) * req.limit))
    ):
        raise ValueError('Unexpected Limitless pagination')
    return last


async def trades(req: GetRecentTrades) -> Row:
    info = market.instrument(await market.resolve(req.symbol))
    if info.model != 'clob':
        raise UnsupportedError('CLOB trades require an exact order-book market', capability='clob')
    if info.decimals != 6:
        raise ValueError('Unexpected collateral scale')
    raw = await get(info.symbol + '/events', page=req.page, limit=req.limit)
    items = rows(raw.get('events'))
    last = pages(req, raw, len(items))
    data = [event(req, info, i) for i in items]
    if any(epoch_ms(a['timestamp']) < epoch_ms(b['timestamp']) for a, b in pairwise(data)):
        raise ValueError('Unexpected Limitless trade ordering')
    return prints.report(req, data) | {
        'conditionId': info.condition_id,
        'tradeStatus': 'MINED',
        'quantityUnit': 'raw',
        'amountDecimals': 6,
        'collateralCurrency': info.currency,
        'page': req.page,
        'totalRows': raw.get('totalRows'),
        'nextPage': req.page + 1 if req.page < last else None,
    }
