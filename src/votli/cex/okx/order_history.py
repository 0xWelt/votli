"""OKX terminal orders. Use the order ID cursor, never a fill or a timestamp."""

from asyncio import sleep
from typing import TYPE_CHECKING

from votli.cex import order_history
from votli.cex.common import number, positive
from votli.cex.okx import client as api
from votli.cex.okx import queries
from votli.cex.runtime import order_id


if TYPE_CHECKING:
    from votli.cex.common import Row


PAGE = 100
MAX_PAGES = 256


def ordinary(raw: Row) -> Row:
    result = queries.summary(raw, 'detail') | queries.pick(raw, 'cTime fillTime tradeId algoId')
    if raw.get('ordType') == 'rpi':
        result['ordType'] = 'rpi'
    if (
        raw.get('instType') != 'SWAP'
        or result.get('tdMode') not in ('isolated', 'cross')
        or result.get('state') not in ('canceled', 'mmp_canceled', 'filled')
        or result.get('side') not in ('buy', 'sell')
        or result.get('posSide') not in ('long', 'short', 'net')
        or result.get('ordType')
        not in ('market', 'limit', 'post_only', 'fok', 'ioc', 'optimal_limit_ioc', 'rpi')
    ):
        raise ValueError('Unexpected OKX completed order')
    size, done = positive(result.get('sz')), number(result.get('accFillSz'))
    if done > size or (result['state'] == 'filled' and done != size):
        raise ValueError('Inconsistent OKX order execution quantities')
    return result


async def orders(symbol: str, auth: api.Auth) -> Row:
    window = order_history.recent()
    params = {
        'instType': 'SWAP',
        'begin': str(window[0]),
        'end': str(window[1] - 1),
        'limit': str(PAGE),
    }
    data: list[Row] = []
    for _ in range(MAX_PAGES):
        page = await queries.scoped(api.ORDER_HISTORY, symbol, auth, **params)
        if len(page) > PAGE:
            raise ValueError('Oversized OKX order history page')
        for raw in page:
            item = ordinary(raw)
            oid = order_id(str(item.get('ordId')))
            if 'after' in params and int(oid) >= int(params['after']):
                raise ValueError('Non-decreasing OKX order history cursor')
            params['after'] = oid
            data.append(item)
        if len(page) < PAGE:
            break
        await sleep(0.055)
    else:
        raise ValueError('OKX order history pagination limit exceeded')
    return order_history.report(
        symbol,
        data,
        window,
        source=api.ORDER_HISTORY,
        scope='completed',
        warning='仅近七天创建的已结束委托。未完全成交的撤单仅保留两小时，另查当前挂单。',
    )
