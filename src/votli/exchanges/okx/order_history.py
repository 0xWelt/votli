"""OKX terminal orders. Use the order ID cursor, never a fill or a timestamp."""

from asyncio import sleep
from typing import TYPE_CHECKING

from votli.core.rest import text
from votli.core.values import epoch_ms, number, positive
from votli.exchanges.okx import algos, queries
from votli.exchanges.okx import client as api
from votli.exchanges.okx.order import instrument_type, product_name
from votli.products import order_history
from votli.products.receipts import order_id


if TYPE_CHECKING:
    from votli.core.values import Row


PAGE = 100
MAX_PAGES = 256


def ordinary(raw: Row, symbol: str) -> Row:
    result = queries.summary(raw, 'detail') | queries.pick(raw, 'cTime fillTime tradeId algoId')
    option = instrument_type(symbol) == 'OPTION'
    types = ('market', 'limit', 'post_only', 'fok', 'ioc', 'optimal_limit_ioc', 'rpi')
    if option:
        types += ('mmp', 'mmp_and_post_only', 'op_fok')
    if raw.get('ordType') == 'rpi':
        result['ordType'] = 'rpi'
    if (
        raw.get('instType') != instrument_type(symbol)
        or result.get('tdMode')
        not in (('isolated', 'cross', 'cash') if option else ('isolated', 'cross'))
        or result.get('state') not in ('canceled', 'mmp_canceled', 'filled')
        or result.get('side') not in ('buy', 'sell')
        or result.get('posSide') not in (('net',) if option else ('long', 'short', 'net'))
        or result.get('ordType') not in types
    ):
        raise ValueError('Unexpected OKX completed order')
    size, done = positive(result.get('sz')), number(result.get('accFillSz'))
    if done > size or (result['state'] == 'filled' and done != size):
        raise ValueError('Inconsistent OKX order execution quantities')
    return result


async def orders(symbol: str, auth: api.Auth, window: tuple[int, int] | None) -> Row:
    window = window or order_history.recent()
    params = {
        'instType': instrument_type(symbol),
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
            item = ordinary(raw, symbol)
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


STATES = ('effective', 'canceled', 'order_failed')


def child_ids(raw: Row, key: str) -> list[str]:
    values = raw.get(key, [])
    if type(values) is not list:
        raise ValueError('Expected a list of generated OKX IDs')
    ids = [order_id(text(x)) for x in values]
    if len(set(ids)) != len(ids):
        raise ValueError('Repeated generated OKX ID')
    return ids


def strategy(raw: Row, symbol: str) -> Row:
    return with_children(raw, algos.summary(raw), symbol, product_name(symbol))


def with_children(raw: Row, result: Row, symbol: str, product: str) -> Row:
    children = child_ids(raw, 'ordIdList')
    if raw.get('ordId') not in ('', None):
        latest = order_id(text(raw['ordId']))
        if children and latest not in children:
            raise ValueError('Unexpected latest OKX child order')
        if not children:
            children.append(latest)
    if raw.get('triggerTime') not in ('', None):
        result['triggerTime'] = str(epoch_ms(raw['triggerTime']))
    result.update(
        ordIdList=children,
        subAlgoIdList=child_ids(raw, 'subAlgoIdList'),
        orderLookups=order_history.lookups('okx', symbol, children, product=product),
    )
    return result


async def strategies(symbol: str, auth: api.Auth) -> Row:
    window = order_history.recent()
    seen: set[str] = set()
    data: list[Row] = []
    requests = 0
    # OKX has no time bounds here. Page every family/state by ID and filter locally.
    for group in algos.GROUPS:
        for state in STATES:
            allowed = (state, 'partially_failed') if state == 'order_failed' else (state,)
            params = {
                'instType': instrument_type(symbol),
                'ordType': group,
                'state': state,
                'limit': str(PAGE),
            }
            while True:
                if requests >= MAX_PAGES:
                    raise ValueError('OKX strategy pagination limit exceeded')
                if requests:
                    await sleep(0.11)
                requests += 1
                page = await queries.scoped(api.ALGO_HISTORY, symbol, auth, **params)
                if len(page) > PAGE:
                    raise ValueError('Oversized OKX strategy page')
                for raw in page:
                    oid = order_id(text(raw.get('algoId')))
                    if (
                        raw.get('instType') != instrument_type(symbol)
                        or raw.get('ordType') not in group.split(',')
                        or raw.get('state') not in allowed
                        or oid in seen
                        or ('after' in params and int(oid) >= int(params['after']))
                    ):
                        raise ValueError('Mismatched OKX strategy page')
                    seen.add(oid)
                    params['after'] = oid
                    if window[0] <= epoch_ms(raw.get('cTime')) < window[1]:
                        data.append(strategy(raw, symbol))
                if len(page) < PAGE:
                    break
    return order_history.report(
        symbol,
        data,
        window,
        source=api.ALGO_HISTORY,
        scope='completed',
        kind='algo_orders',
        warning='仅返回近七天创建的已结束策略。触发不代表成交，须另查子单和成交记录。',
    ) | {
        'orderTypes': [kind for group in algos.GROUPS for kind in group.split(',')],
        'stateFilters': list(STATES),
    }
