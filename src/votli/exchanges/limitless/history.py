"""Public observations for exactly one Limitless market instance."""

from decimal import Decimal
from typing import Literal

from pydantic import Field

from votli.core import models as m
from votli.core.rest import decimal_string, rows, text
from votli.core.values import Row, epoch_ms, number
from votli.exchanges.limitless import market
from votli.exchanges.limitless.client import get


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
